# Completion rewards

Open **Completion reward** in a puzzle, series, or collection editor to set
a message, an image, or both. The editor shows a saved preview and lets you
remove the image or clear the reward. Image uploads accept PNG, JPEG, or WebP
up to 8 MB and 16 megapixels. An image needs a description for assistive
technology.

Players earn rewards from accepted personal puzzle progress and correct
answers. For a series, every currently published, enabled, and unarchived
stage must be complete, including protected stages the player can solve
through the usual unlock flow. For a collection, only entries eligible for
the player's collection view count. Empty scopes cannot award a reward.
Group Solve sessions and guest links keep their existing completion displays.

The server checks current membership on the next eligible completed save.
Adding a required puzzle before earning delays that reward until the new
requirement is met. An earned receipt survives later membership edits, resets,
and replay. Editing a reward changes the content available to existing
earners. Clearing it or losing access to its source hides it. Restoring
access makes the receipt available for review again.

When one save earns several rewards, Puzzary shows them in one dismissible
dialog. Open **Account → My rewards** to revisit available rewards.
Authenticated clients can read the same list at `GET /api/rewards`.
Uncompleted rewards are kept off puzzle, series, collection, and offline
download payloads.

An offline solve stays on the device until the server accepts the queued
progress. Then the account earns any qualifying rewards. The message and
image are available online, and the player can open the gallery if they
dismiss or miss the notification.
