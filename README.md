# Aegis-PLE

An open-source (Apache-2.0) autonomous physical-engineering agent harness for **Google - Agent Harness on Physical-Engineering's Last Exam (PLE)**.

## Architecture

Aegis-PLE targets the core failure modes observed in physical-engineering agent benchmarks (hard safety/feasibility gate failures, drawing/callout misreads, superseded document confusion, uncached Excel formulas, and prompt-cache waste):

1. **Phase 0 — Zero-Token Pre-Flight Recon (`recon.py`):** Inventories the task workspace, file types, revision/superseded paths, and pre-installed Python engineering libraries/CLI tools in a single read-only command before Turn 1.
2. **Multimodal & Engineering Tool Suite (`tools.py`):**
   - Container `bash`, paged `read_file`, `write_file`, `edit_file`, and lazy `mcp_find` / `mcp_call` (avoiding 500 KB MCP schema bloat on world environments).
   - Serve-side `render_pdf` (PyMuPDF page rendering + normalized crop/zoom boxes) and `view_image` with safe multimodal attachment and automatic HTTP 400 text-only fallback.
   - Deterministic `audit_deliverable` for `.zip`, `.xlsx` (formula errors + uncached formula check), `.docx` (placeholder scan), `.pdf`, `.json`, `.csv`, `.py`, `.ifc`, and `.dxf`.
3. **Cache-First Streaming Engine (`llm.py`):** Preserves Gemini `extra_content` thought signatures and Claude signed `thinking_blocks` + `cache_control` breakpoints, uses gateway-default highest reasoning effort (`XHIGH` on `google-cloud/gemini-4-neon`), and performs deadline-aware retries and compaction.
4. **Independent Licensed-Reviewer Verifier (`verifier.py`):** Runs a clean-context read-only audit of deliverables on disk, routing concrete `[BLOCKER]` / `[MAJOR]` defects back into the warm Lead Engineer conversation (up to `AEGIS_MAX_VERIFY_ROUNDS` rounds).

## Local Checks

From the root of `google-research/ple`:

```bash
uv run python -m kit validate ../aegis-ple
uv run python -m kit build ../aegis-ple
uv run python -m kit check ../aegis-ple --cancel-test --env-file local.env
uv run python eval/run.py ../aegis-ple --env-file local.env
uv run python -m kit artifacts ../aegis-ple
```

## License

Apache License 2.0. See [LICENSE](LICENSE).
