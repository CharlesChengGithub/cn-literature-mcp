# cn-literature-mcp

Chinese academic literature search & reference verification MCP server for Claude Code.

Uses [NCPSSD (国家哲学社会科学文献中心)](https://www.ncpssd.cn/) as the primary data source, with multi-strategy search and Crossref fallback.

## Features

- **search_chinese_literature** - Search 2400+ Chinese social science journals (CSSCI core journals included)
- **verify_chinese_reference** - Verify if a Chinese reference is real using multi-strategy search:
  1. Title search (exact)
  2. Author + journal combined search
  3. Author-only search
  4. Short keyword search
  5. Crossref fallback (for papers with DOIs)
- **batch_verify_references** - Batch verify multiple references at once

## Installation

### Prerequisites

- Python 3.10+
- [Claude Code](https://docs.anthropic.com/en/docs/claude-code)

### Setup

```bash
# Clone the repository
git clone https://github.com/CharlesChengGithub/cn-literature-mcp.git
cd cn-literature-mcp

# Install dependencies
pip install -r requirements.txt

# Add to Claude Code (user-level, available in all projects)
claude mcp add cn-literature -s user -- python /path/to/cn-literature-mcp/server.py
```

## Usage

Once added to Claude Code, the tools are available automatically. Example prompts:

```
Search for papers about "处置效应" in Chinese academic journals.

Verify this reference: 赵学军, 王永宏. 中国股市处置效应的实证分析. 金融研究, 2001.

Batch verify the Chinese references in my paper.
```

### Verdict Levels

| Verdict | Score | Meaning |
|---------|-------|---------|
| `VERIFIED` | ≥ 0.8 | High-confidence match found in NCPSSD |
| `LIKELY_EXISTS` | 0.5 - 0.8 | Partial match, likely real but verify details manually |
| `UNCERTAIN` | 0.3 - 0.5 | Low match, could be title variation or uncovered journal |
| `NOT_FOUND` | < 0.3 | No match in NCPSSD (does NOT mean fabricated — NCPSSD coverage is incomplete) |

### Important Limitations

- **NCPSSD coverage is incomplete** — especially for papers before 2005 and some post-2010 issues. `NOT_FOUND` does not prove a reference is fabricated.
- For critical verification, always cross-check on [CNKI (知网)](https://www.cnki.net/) manually.
- Non-social-science journals (e.g., 计算机学报) may not be covered.
- Rate limiting: the server adds small delays between requests to be respectful to NCPSSD.

## Data Sources

| Source | Role | Coverage |
|--------|------|----------|
| [NCPSSD](https://www.ncpssd.cn/) | Primary | 2400+ Chinese social science journals, free & open |
| [Crossref](https://www.crossref.org/) | Fallback | Limited Chinese coverage, but some CSSCI journals have DOIs |

## License

MIT
