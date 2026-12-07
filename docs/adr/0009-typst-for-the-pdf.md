# 9. The resume PDF is rendered with Typst

- **Status:** accepted, Block 4 (2026-12-06)

## Context

The resume must be one page, look the same everywhere, and render inside a serverless function with no system libraries.

## Decision

- The `typst` Python package compiles a template in-process to PDF bytes. The data goes in as JSON (`sys.inputs`). Only the fonts embedded in the package are used (Libertinus Serif, OFL), so output never depends on the machine.
- If it runs over one page, the lowest-ranked lines are dropped and it's rendered again, at most 3 more times.
- The PDF goes to a private Supabase Storage bucket through its S3 API with a small standard-library SigV4 signer (no boto3, tens of MB lighter). Downloads and share links redirect to 60-second presigned URLs.

## Consequences

- About 12 ms per render after the first (681 ms loading typst in a fresh process).
- One template, by design.

## Alternatives considered

- **WeasyPrint or headless Chrome:** need system libraries or a browser binary in the function.
- **ReportLab:** layout by hand, harder to keep to one page.
