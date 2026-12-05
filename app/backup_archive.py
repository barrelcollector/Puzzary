"""Portable, authenticated encryption for server backup archives."""
from contextlib import contextmanager
from pathlib import Path
import os
import tempfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


MAGIC = b"PUZZARY-BACKUP\x01"
SALT_SIZE = 16
NONCE_SIZE = 12
TAG_SIZE = 16
HEADER_SIZE = len(MAGIC) + SALT_SIZE + NONCE_SIZE
CHUNK = 1024 * 1024
MAX_ARCHIVE = 512 * 1024 * 1024
MAX_CONTENT = 2 * 1024 * 1024 * 1024


class BackupError(ValueError):
    """Safe to show to an authorized administrator."""


def passphrase_bytes(passphrase):
    raw = passphrase.encode("utf-8")
    if len(passphrase) < 12 or len(raw) > 256:
        raise BackupError("Use a backup passphrase of at least 12 characters and at most 256 UTF-8 bytes.")
    return raw


def passphrase_key(passphrase, salt):
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(passphrase_bytes(passphrase))


def private_file(path: Path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def seal(source, destination: Path, passphrase: str):
    if os.fstat(source.fileno()).st_size + HEADER_SIZE + TAG_SIZE > MAX_ARCHIVE:
        raise BackupError("The backup exceeds the 512 MiB encrypted archive limit. Use a host-side backup.")
    salt, nonce = os.urandom(SALT_SIZE), os.urandom(NONCE_SIZE)
    header = MAGIC + salt + nonce
    cipher = Cipher(algorithms.AES(passphrase_key(passphrase, salt)), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(header)
    source.seek(0)
    with private_file(destination) as encoded:
        encoded.write(header)
        while data := source.read(CHUNK):
            encoded.write(cipher.update(data))
        encoded.write(cipher.finalize())
        encoded.write(cipher.tag)
        encoded.flush()
        os.fsync(encoded.fileno())


@contextmanager
def unseal(source: Path, passphrase: str, scratch: Path):
    with source.open("rb") as encoded, tempfile.TemporaryFile(dir=scratch) as plain:
        total = os.fstat(encoded.fileno()).st_size
        if not HEADER_SIZE + TAG_SIZE < total <= MAX_ARCHIVE:
            raise BackupError("The file is incomplete or exceeds the 512 MiB archive limit.")
        header = encoded.read(HEADER_SIZE)
        if not header.startswith(MAGIC):
            raise BackupError("This file is not a supported Puzzary backup.")
        salt = header[len(MAGIC):len(MAGIC) + SALT_SIZE]
        nonce = header[-NONCE_SIZE:]
        encoded.seek(total - TAG_SIZE)
        tag = encoded.read(TAG_SIZE)
        cipher = Cipher(algorithms.AES(passphrase_key(passphrase, salt)), modes.GCM(nonce, tag)).decryptor()
        cipher.authenticate_additional_data(header)
        encoded.seek(HEADER_SIZE)
        remaining = total - HEADER_SIZE - TAG_SIZE
        while remaining:
            data = encoded.read(min(CHUNK, remaining))
            if not data:
                raise BackupError("The file ended unexpectedly.")
            plain.write(cipher.update(data))
            remaining -= len(data)
        try:
            plain.write(cipher.finalize())
        except InvalidTag as error:
            raise BackupError("The passphrase is incorrect or the backup has been altered.") from error
        plain.seek(0)
        yield plain
