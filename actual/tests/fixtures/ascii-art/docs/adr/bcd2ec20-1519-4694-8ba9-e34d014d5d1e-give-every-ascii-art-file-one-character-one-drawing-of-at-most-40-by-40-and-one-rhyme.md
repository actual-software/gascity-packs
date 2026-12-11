---
version: 2
name: bcd2ec20-1519-4694-8ba9-e34d014d5d1e-give-every-ascii-art-file-one-character-one-drawing-of-at-most-40-by-40-and-one-rhyme
description: Give every ASCII art file one character, one drawing of at most 40 by 40 and one rhyme
metadata:
  actual:
    adr_id: bcd2ec20-1519-4694-8ba9-e34d014d5d1e
    status: accepted
  scope:
    root: .
    paths:
      - ascii/**
---

# Give every ASCII art file one character, one drawing of at most 40 by 40 and one rhyme

Status: accepted
Date: 2026-12-11
Deciders: ascii-art maintainers

## Context

- Agents add ASCII art files for the letters a to z and the numbers 1 to 100 in batches, and people and other agents review each batch.
- Without fixed constraints each batch drifts in file names, layout and size, so reviews argue about shape instead of the drawing and the rhyme.
- The rules are narrow on purpose, so that a script can check each one: read the file name, count the headings, measure the code block.
- Style is out of scope here: stroke weight, case symmetry and visual balance are left to the reviewers.

## Decision

1. MUST: Files live in `ascii/` at the repository root, with no subdirectories.
2. MUST: Each file is named `<character>.md`, where `<character>` is a single lowercase letter from `a` to `z` or a decimal number from `1` to `100` with no leading zeros.
3. MUST: `ascii/` holds no files other than the ones named after a character.
4. MUST: The file has exactly one H1 heading, whose text is the character itself: uppercased for a letter (`# A`), the bare digits for a number (`# 42`).
5. MUST: The file has exactly one fenced code block, with the language identifier `text`, and the ASCII art is inside it.
6. MUST: The file has exactly one rhyme, a two-line couplet of plain prose after the code block, with no heading of its own.
7. MUST: The file holds the heading, the code block and the rhyme in that order and nothing else: no other sections, headings, blockquotes, lists, images, links, HTML or trailing content.
8. MUST: The ASCII art is at most 40 lines tall, not counting the fence lines.
9. MUST: The ASCII art is at most 40 columns wide, measured as the character count of its longest line.
10. MUST: The ASCII art uses printable ASCII only (code points 0x20 to 0x7E), with no tabs and no trailing whitespace on any line.
11. MUST: The rhyme is exactly two lines of text.
12. MUST: Each rhyme line is one sentence or sentence fragment, and the two lines rhyme.
13. MUST: The rhyme is plain text, with no markdown formatting: no bold, italics, links or inline code.

## Rationale

- One file per character, named after it, lets an agent find, add or replace a character without reading the others.
- A drawing of at most 40 by 40 stays readable in a terminal and in a pull request's diff.
- A fixed order of heading, drawing and rhyme lets a script find each part without parsing prose.
- Printable ASCII with no tabs or trailing spaces renders the same in every editor and terminal.

## Consequences

Positive:
- Every rule has a mechanical check, so a change that breaks one can fail before anyone reviews it.
- Files from different batches and different agents read as one set.

Negative:
- A character that needs more than 40 columns or 40 lines has to be redrawn smaller.
- Numbers above 100 and punctuation marks get no file.

## References

- https://en.wikipedia.org/wiki/ASCII#Printable_characters
