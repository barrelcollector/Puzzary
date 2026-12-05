"""Bounded relationship loading and aggregate usage for large dictionaries."""
from types import SimpleNamespace

from sqlalchemy import and_, func, literal, select, union, union_all
from sqlalchemy.orm import defer, selectinload

from app.clues import stored_definition_clues
from app.models import (
    DictionaryDefinition, DictionaryWord, Puzzle, PuzzleTag, WordBank, WordBankWord, dictionary_definition_tag_links,
    collection_tag_links, dictionary_word_tag_links, puzzle_tag_links, word_bank_tag_links,
)


def dictionary_statement(include_properties=True):
    definitions = selectinload(DictionaryWord.definitions)
    if not include_properties:
        definitions = definitions.defer(DictionaryDefinition.properties)
    return select(DictionaryWord).options(
        *([] if include_properties else [defer(DictionaryWord.properties)]),
        selectinload(DictionaryWord.tags),
        selectinload(DictionaryWord.bank_links),
        definitions.selectinload(DictionaryDefinition.tags),
    ).order_by(DictionaryWord.word)


TAG_LINKS = (
    ("puzzles", puzzle_tag_links), ("word_banks", word_bank_tag_links),
    ("words", dictionary_word_tag_links), ("definitions", dictionary_definition_tag_links),
    ("collections", collection_tag_links),
)


def dashboard_dictionary_review(db):
    word, definition = DictionaryWord, DictionaryDefinition
    active = word.archived_at.is_(None) & word.banned_at.is_(None)
    missing = active & ~word.definitions.any(definition.archived_at.is_(None))
    total, banned, archived, missing_count = db.execute(select(
        func.count(word.id), func.count(word.banned_at), func.count(word.archived_at),
        func.count(word.id).filter(missing),
    )).one()
    missing_words = db.execute(select(word.id, word.word, word.display_text)
                               .where(missing).order_by(word.word).limit(8)).all()
    # Clues can be stored in legacy JSON or as tags. Stream only the JSON for
    # definitions without a clue tag, with no ORM hydration or lazy loads.
    candidates = db.scalars(select(definition.properties).join(definition.word).where(
        active, definition.archived_at.is_(None),
        ~definition.tags.any((PuzzleTag.tag_type == "Clue") & (func.trim(PuzzleTag.name) != "")),
    ).execution_options(yield_per=500))
    without_clues = sum(not stored_definition_clues(SimpleNamespace(properties=properties)) for properties in candidates)
    return {
        "counts": {"total_words": total, "banned_words": banned, "archived_words": archived,
                   "words_without_definitions": missing_count, "definitions_without_clues": without_clues},
        "words_without_definitions": missing_words,
    }


def unused_tag_count(db):
    used = union(*(select(links.c.tag_id) for _, links in TAG_LINKS))
    return db.scalar(select(func.count(PuzzleTag.id)).where(PuzzleTag.id.not_in(used))) or 0


def tag_usage_counts(db, tags):
    usage = {tag.id: {name: 0 for name, _ in TAG_LINKS} for tag in tags}
    if not usage:
        return usage
    counts_by_kind = union_all(*(
        select(links.c.tag_id, literal(name), func.count()).where(links.c.tag_id.in_(usage)).group_by(links.c.tag_id)
        for name, links in TAG_LINKS
    ))
    for tag_id, name, count in db.execute(counts_by_kind):
        usage[tag_id][name] = count
    for counts in usage.values():
        counts["total"] = sum(counts.values())
    return usage


def tag_relationship_page(db, tag_id, offset, limit):
    statements = {
        "words": select(DictionaryWord.id, DictionaryWord.word.label("label"))
        .join(dictionary_word_tag_links).where(dictionary_word_tag_links.c.tag_id == tag_id)
        .order_by(DictionaryWord.word, DictionaryWord.id),
        "definitions": select(DictionaryWord.id, DictionaryWord.word.label("label"))
        .join(DictionaryDefinition).join(dictionary_definition_tag_links)
        .where(dictionary_definition_tag_links.c.tag_id == tag_id)
        .order_by(DictionaryWord.word, DictionaryDefinition.id),
        "word_banks": select(WordBank.id, WordBank.name.label("label")).join(word_bank_tag_links)
        .where(word_bank_tag_links.c.tag_id == tag_id).order_by(WordBank.name, WordBank.id),
        "puzzles": select(Puzzle.id, Puzzle.title.label("label")).join(puzzle_tag_links)
        .where(puzzle_tag_links.c.tag_id == tag_id).order_by(Puzzle.title, Puzzle.id),
    }
    return {kind: db.execute(statement.offset(offset).limit(limit)).all()
            for kind, statement in statements.items()}


def automatic_bank_matches(bank_ids):
    w, d = DictionaryWord.__table__, DictionaryDefinition.__table__
    bt, wt, dt = word_bank_tag_links, dictionary_word_tag_links, dictionary_definition_tag_links
    active = and_(w.c.archived_at.is_(None), w.c.banned_at.is_(None))
    by_sense = select(bt.c.word_bank_id, w.c.id.label("word_id"), d.c.id.label("definition_id")).select_from(
        bt.join(dt, bt.c.tag_id == dt.c.tag_id).join(d, d.c.id == dt.c.definition_id).join(w, w.c.id == d.c.word_id)
    ).where(bt.c.word_bank_id.in_(bank_ids), active, d.c.archived_at.is_(None))
    by_word = select(bt.c.word_bank_id, w.c.id.label("word_id"), d.c.id.label("definition_id")).select_from(
        bt.join(wt, bt.c.tag_id == wt.c.tag_id).join(w, w.c.id == wt.c.word_id).outerjoin(
            d, and_(d.c.word_id == w.c.id, d.c.archived_at.is_(None)))
    ).where(bt.c.word_bank_id.in_(bank_ids), active)
    return union(by_sense, by_word).subquery()


def manual_bank_entries(bank_ids):
    word, definition, link = DictionaryWord, DictionaryDefinition, WordBankWord
    return select(word, definition, link.id).select_from(link).join(link.word).outerjoin(link.definition).where(
        link.word_bank_id.in_(bank_ids), word.archived_at.is_(None), word.banned_at.is_(None),
        definition.archived_at.is_(None),
    )


def word_bank_entry_counts(db, banks):
    """Count resolved senses without materializing dictionary JSON or clues."""
    automatic_ids = [bank.id for bank in banks if (bank.payload or {}).get("mode") == "automatic"]
    manual_ids = [bank.id for bank in banks if (bank.payload or {}).get("mode") != "automatic"]
    counts = {}
    if automatic_ids:
        matches = automatic_bank_matches(automatic_ids)
        counts.update(db.execute(select(matches.c.word_bank_id, func.count())
                                 .group_by(matches.c.word_bank_id)).all())
    if not manual_ids:
        return {bank.id: counts.get(bank.id, 0) for bank in banks}
    w, d = DictionaryWord.__table__, DictionaryDefinition.__table__
    links = WordBankWord.__table__
    counts.update(db.execute(select(links.c.word_bank_id, func.count()).select_from(
        links.join(w, w.c.id == links.c.word_id).outerjoin(d, d.c.id == links.c.definition_id)
    ).where(links.c.word_bank_id.in_(manual_ids), w.c.archived_at.is_(None), w.c.banned_at.is_(None),
            d.c.archived_at.is_(None)).group_by(links.c.word_bank_id)).all())
    return {bank.id: counts.get(bank.id, 0) for bank in banks}


def admin_bank_entry_page(db, bank, offset, limit):
    word, definition = DictionaryWord, DictionaryDefinition
    if (bank.payload or {}).get("mode") == "automatic":
        matches = automatic_bank_matches([bank.id])
        statement = select(word, definition, matches.c.definition_id).select_from(matches).join(
            word, matches.c.word_id == word.id,
        ).outerjoin(definition, matches.c.definition_id == definition.id).order_by(
            word.word, definition.position, definition.id,
        )
    else:
        statement = manual_bank_entries([bank.id]).order_by(WordBankWord.position, WordBankWord.id)
    return db.execute(statement.options(selectinload(definition.tags)).offset(offset).limit(limit)).all()
