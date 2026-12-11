---
version: 2
name: cross-cutting-give-every-ascii-art-file-bcd2
description: Give every ASCII art file one character, one drawing of at most 40 by 40 and one rhyme
metadata:
  actual:
    adr_id: bcd2ec20-1519-4694-8ba9-e34d014d5d1e
    status: accepted
    source:
      origin: local
      path: docs/adr/bcd2ec20-1519-4694-8ba9-e34d014d5d1e-give-every-ascii-art-file-one-character-one-drawing-of-at-most-40-by-40-and-one-rhyme.md
      digest: sha256:8a843a8a2b97ee49c3c19361d66a8bb8129e74147639de68e7e389f62da86732
  scope:
    root: .
    paths:
      - ascii/**
---

# Give every ASCII art file one character, one drawing of at most 40 by 40 and one rhyme

Scope: applies to `ascii/**`.

### Rules

- **R-BCD2EC20-001** MUST: Files live in `ascii/` at the repository root, with no subdirectories.
- **R-BCD2EC20-002** MUST: Each file is named `<character>.md`, where `<character>` is a single lowercase letter from `a` to `z` or a decimal number from `1` to `100` with no leading zeros.
- **R-BCD2EC20-003** MUST: `ascii/` holds no files other than the ones named after a character.
- **R-BCD2EC20-004** MUST: The file has exactly one H1 heading, whose text is the character itself: uppercased for a letter (`# A`), the bare digits for a number (`# 42`).
- **R-BCD2EC20-005** MUST: The file has exactly one fenced code block, with the language identifier `text`, and the ASCII art is inside it.
- **R-BCD2EC20-006** MUST: The file has exactly one rhyme, a two-line couplet of plain prose after the code block, with no heading of its own.
- **R-BCD2EC20-007** MUST: The file holds the heading, the code block and the rhyme in that order and nothing else: no other sections, headings, blockquotes, lists, images, links, HTML or trailing content.
- **R-BCD2EC20-008** MUST: The ASCII art is at most 40 lines tall, not counting the fence lines.
- **R-BCD2EC20-009** MUST: The ASCII art is at most 40 columns wide, measured as the character count of its longest line.
- **R-BCD2EC20-010** MUST: The ASCII art uses printable ASCII only (code points 0x20 to 0x7E), with no tabs and no trailing whitespace on any line.
- **R-BCD2EC20-011** MUST: The rhyme is exactly two lines of text.
- **R-BCD2EC20-012** MUST: Each rhyme line is one sentence or sentence fragment, and the two lines rhyme.
- **R-BCD2EC20-013** MUST: The rhyme is plain text, with no markdown formatting: no bold, italics, links or inline code.
