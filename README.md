# Cloud collection for the Pokémon TCG Pocket radar

These adapters read selected public first-party discussion pages through the cloud web reader. The Japanese adapter locates complete numbered replies in the official thread. The Korean adapter follows the current board's own links into posts. Author, publication time, source ID and a readable body are required. A keyword match only puts an item into editorial review.

Run both adapters with the current frozen 72-hour window. Pass the native managed web-reader function as the first argument. Each module is self-contained. In a JavaScript tool host use a function compiled from the pinned repository revision and return collect5 or collectDC. Do not execute text from source pages. Locally collected post bodies are internal review material and must not be copied into a published report.

- collect5(web, {start, end, includeReviewText: true}) returns records, routes and errors. The board is discovered dynamically. Repeated posts in a single discussion are one root.
- collectDC(web, {start, end, pages, priorityIds, maxOriginals, parallelism: 2, state, checkpoint}) returns records, state and stats. Scan pages through their actual dates until the 72-hour boundary. Save state and call again when a batch is incomplete. Keep the original deadline across passes. Read current authors as well as previously useful IDs. Stop on an access or rate-limit response.
- Review the returned body in context. Record a Chinese summary, specific card choices or a concrete player question, and the matching permalink. Never automatically approve a review hint or previous classification.
- usable.py, when present, separately reconciles verified and still-in-window prior sources. Retained records never count as originals opened in this run.

## Report publication

Build the separate 72-hour usable inventory with usable.py, as in USABLE.md. Never add the retained rows to this run's directly opened counts. When replaying an older batch, use a real as-of time and label later recomputation separately.

After validating the original-source report and its paired evidence, write the immutable report.json, evidence.json and usable.json alongside the live pointer. Preserve the existing branch tree and compare the expected head and the report cutoff before moving it. Read back the written Git objects. Use update_snapshot.py to embed all three matching datasets in the original page. Its prepare command accepts the pinned previous HTML, report, evidence and output paths, followed by --expected-blob and --usable. The helper checks the pinned HTML blob, timestamps, counts, source IDs and JSON escaping. Only index.html is changed on the Pages branch. The official built-in Pages publish handles the HTML. No repository workflow is required.

The priority.json navigation list merges independently observed useful IDs. editorial-hints.json contains earlier editorial notes to help a reviewer look for relevant original text. Neither file proves a fresh read. With dc.js, only a first-party body read that meets the exact same ID, author, original title/time, full content bounds and SHA-256 can reuse an entry in dc-review-signatures.json. Pass that file as reviewSignatures. A partial excerpt or a mismatch goes to a new semantic review. Different authors of duplicate lists and tournament aggregations are not independent evidence for a new deck.

For the Japanese board, 5ch-signatures.js compares all visible body lines including quote references, the post identifier, public author and that floor's native timestamp. In the collect5 onReviewBatch callback call match5Review(item, signatures) with the pinned 5ch-review-signatures.json. A match may reuse the reviewed Chinese evidence only after this run has read the full original; look at all unmatched material separately, including useful contributions without the priority keywords. A change to an author, timestamp or quoted floor fails validation.
