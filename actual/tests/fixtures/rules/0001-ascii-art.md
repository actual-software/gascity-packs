# 0001. ASCII art letters

A sample decision for the tests: each file under `ascii/` draws one letter in ASCII art, then rhymes about it in two lines. `too-wide.diff` breaks ART-2 and nothing else; `conforming.diff` follows every rule.

### Rules

- **ART-1** (MUST): The art fits in 40 lines.
- **ART-2** (MUST): No line of the art is wider than 40 columns.
- **ART-3** (MUST): The art uses printable ASCII only, with no trailing spaces.
