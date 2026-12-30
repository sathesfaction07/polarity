# ADR 003: Preview a rule change on your own items

## Why

`diff` says what a change means: "an item with blade and without toy now matches". The person who has to approve the change asks what happens on Monday. How many of our listings get blocked, which ones, and are they the right ones? That depends on the items, so the items are part of the question.

## Decisions

**Only changes are shown.** Everything both versions treat alike is left out. The changes are put together by the words that caused them, because 58 lines with the same reason are one finding.

**The reason is a proof, not a guess.** The keywords named settle the result: whatever the other keywords of the rule did, it would come out the same. A test checks this on 500 random rules by trying every combination of the others.

**A rule set counts as a whole.** An item that another rule still blocks is not "let through".

**Whole words.** `knife` doesn't find `knives`. Finding it would need a word list for every language, and a guess in a rule that blocks things is worse than a clear limit.

**Keywords that no item has are named.** Without that, "0 items change" looks like "nothing can happen".

**Checked against a search engine.** The matching is compared with SQLite's full-text search on 3,000 random rules. The two were written by different people and must find the same items.
