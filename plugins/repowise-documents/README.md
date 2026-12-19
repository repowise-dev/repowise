# repowise-documents

PDF and Word documents for [repowise](https://github.com/repowise-dev/repowise).
Search and answers read the text of `.pdf` and `.docx` files, with a section
per PDF page or Word heading, cited by the original path
(`docs/spec.pdf#page-2`). Without it repowise skips those files.

It is a `document-extractors` plugin registered as `documents`. It reads PDFs
with [pypdf](https://pypi.org/project/pypdf/) and Word files with
[python-docx](https://pypi.org/project/python-docx/), both pure Python.

## Install

```bash
repowise plugins add documents
repowise init
```

`repowise plugins add` (repowise 0.64 or later) installs it where repowise
runs, whether that is a `uv tool`, `pipx`, virtualenv or conda install. By
hand, install it into the same environment as repowise (`pipx inject repowise
repowise-documents`, or `pip install repowise-documents` with repowise's own
pip), then check it with `repowise plugins`, which shows `.pdf` and `.docx`
owned by `documents`.

Run `repowise init` once after installing, so the PDF and Word files already
in the repository are read. From then on `repowise update` reads one when it
changes. It needs no settings.

Installing it is the opt-in. To leave some files out, exclude them
(`repowise config set exclude_patterns '["*.pdf"]'`, or `-x "*.pdf"` on
`repowise init`). Exclusions apply before any text is read.

## What it reads

**PDF.** Each page's text goes under `## Page N`, so each page is its own
section. A page with no text (a blank page, or a scanned page with no text
layer) is left out, and so is a page that cannot be read, with a warning.
Reading stops after the first 500 pages, and the text ends with a
`## Pages not read` section saying how many were read
(`Read the first 500 of 812 pages.`).

**Word (`.docx`).** Paragraphs and tables in document order. A paragraph styled
`Heading 1` to `Heading 6` becomes a Markdown heading of that level (`Heading
7` to `Heading 9` read as level 6), so each heading starts a section. A table gives
one line per row, its cells joined by ` | `. Headers, footers, comments and
images are not read. The older `.doc` format is not supported.

Extracted text is not Markdown, so a line that would read as a heading or a
code fence (it starts with `#`, three backticks or `~~~` after any leading
spaces) gets a backslash in front. A page line `# apt install foo` stays in
its page's section.

## Limits

| Limit | Value |
|-------|-------|
| Source file | 10 MiB. A larger file is skipped |
| PDF pages read | 500 |
| Time per file | repowise's per-file deadline, 60 seconds by default (`REPOWISE_PARSE_TIMEOUT_S`) |

A file that cannot be read (a damaged or password-protected PDF, a file that is not a
Word document) gives an empty document and a warning naming it, and the run
carries on. Its file stays in the index with no sections. The result is
cached with the file's bytes, so it is read again once the file changes.

A file that runs past the per-file deadline still stops the run, as any
document extractor's timeout does. The page cap keeps a PDF well inside it:
500 pages of a long text-heavy book took about 6 seconds to read in testing.

## Develop

```bash
pip install -e "plugins/repowise-documents[test]"
pytest plugins/repowise-documents/tests
```

How to write, test and publish a plugin is in the
[plugin guide](https://github.com/repowise-dev/repowise/blob/main/docs/reference/PLUGINS.md).
