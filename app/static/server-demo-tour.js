(() => {
  const publisher = document.querySelector("[data-publish-preview]");
  const moderator = document.querySelector("[data-moderation-preview]");
  const publisherButton = publisher.querySelector("button");
  const moderatorButton = moderator.querySelector("button");

  const publication = {
    draft: "Draft. Players wouldn’t see it in the library yet.",
    scheduled: "Scheduled. Players would see it after the publication time.",
    published: "Published. Players could now find it in the library.",
  };
  const moderation = {
    lock: "Joining is locked. Alex and Jordan stay in the room.",
    spectator: "Alex is now a spectator and can watch without making moves.",
    remove: "Alex has been removed. Jordan remains in the room.",
  };

  publisherButton.addEventListener("click", () => {
    const title = publisher.querySelector("input").value.trim() || "Untitled puzzle";
    const selected = publisher.querySelector("select").value;
    publisher.querySelector("[role=status]").textContent = `${title} — ${publication[selected]}`;
  });

  moderatorButton.addEventListener("click", () => {
    const selected = moderator.querySelector("select").value;
    moderator.querySelector("[role=status]").textContent = moderation[selected];
  });

  publisherButton.disabled = false;
  moderatorButton.disabled = false;
})();
