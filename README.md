# Aegis-PLE v2 — Dual-Container Physical-Engineering Agent Harness

**Aegis-PLE v2** is a clean-room, Apache-2.0 licensed autonomous agent harness built for **Google - Agent Harness on Physical-Engineering's Last Exam (PLE)**.

## Key Architectural Pillars (100% Domain-General, Zero Task Hardcoding)

1. **Frozen-Prefix Native Gemini Transport (`llm.py`)**
   - Speaks native Gemini `generateContent` / `streamGenerateContent` via `google-genai` (`GOOGLE_GEMINI_BASE_URL`) on Gemini models while preserving a hardened OpenAI Chat Completions / Responses API path for Claude, GLM, GPT-OSS, Gemma, and Llama models.
   - Replays returned model `Part` objects verbatim for lossless `thought_signature` preservation across parallel tool calls.
   - Keeps `system_instruction`, `tools[]`, and `thinking_level` byte-frozen from Turn 1 to completion (preserving Gemini 4's 95% implicit KV prefix cache discount) and uses 65,536-token output ceiling + 620K-token milestone compaction + ingestion-time output offloading (>12 KB saved to `/tmp/.ple_harness/obs/`).
2. **Dual-Container Serve-Side Deterministic Engineering Workbench (`aegis_eng.py`, `tools.py`)**
   - Exposes `serve_python` running inside `/opt/harness/venv` (2 CPUs, 4 GB RAM, `OPENBLAS_NUM_THREADS=2`, `OMP_NUM_THREADS=2`, `MALLOC_ARENA_MAX=2`) with pre-installed `numpy`, `scipy`, `pandas`, `ortools` (CP-SAT/MILP), `pulp`, `pint`, `sympy`, `networkx`, `ifcopenshell`, `ifcclash`, `trimesh`, `rtree`, `shapely`, `ezdxf`, `formualizer`, `wolfxl`, `openpyxl`, `pymupdf`, `pdfplumber`, `matplotlib`, and `python-docx`.
   - **Zero-LibreOffice Rust Excel Recalculation & 6-Invariant Auditor (`formualizer` + `wolfxl`):** Evaluates 400+ Excel formulas, writes cached values back to disk (`data_only=True` never sees `None`), and checks errors, circular references, hardcoded overrides, external links, and text-stored numbers.
   - **OOM-Safe Isolated IFC4 & 3D MEP Clash Auditor + Orthogonal A* Router:** Runs single-threaded `ifcopenshell.geom.iterator` (`permissive-shape-reuse=True`, `use-world-coords=False`) inside a spawned subprocess with `rtree` 3D broadphase, exact overlap/clearance checking, `networkx` connectivity checking, 2D XY/XZ PNG renders, and a domain-general clearance-inflated 3D orthogonal A* router (`aegis_eng.route_3d_mep`).
   - **Unit-Safe Engineering Registry (`pint`) & Cross-Deliverable Numerical Parity Auditor:** Deterministically catches unit-conflation errors (`psf` vs `plf`, `mm` vs `ft`, `kW` vs `kVA`, $\sqrt{3}$) and cross-file discrepancies.
3. **Hybrid Gridded Drawing Reader & Progressive MCP Bridge (`tools.py`, `recon.py`)**
   - `index_pdf` provides zero-vision-token vector/title-block/table indexing.
   - `render_pdf` overlays a 4×4 `A1`–`D4` coordinate grid on overviews and zooms crystal-clear (`grid_cell` / `crop` at 260–300 DPI) paired with co-registered vector text and native `media_resolution`.
   - Static `mcp_find` + `mcp_call` progressive MCP discovery keeps tool schemas fixed and enforces correspondence-first sweeping on workplace app tasks.
4. **Contract-First Verification, Physically Blinded PE Reviewer, & Selective Rescue (`harness.py`, `verifier.py`, `prompts.py`)**
   - Enforces upfront `/tmp/.ple_harness/verify_task_contract.py` synthesis with SHA-256 tamper monitoring.
   - Runs a Two-Phase `G = 1` Feasibility Lock → `O'` Mathematical Optimization protocol (`scipy`/`ortools`/`pulp`).
   - Runs a physically blinded fresh-context read-only Adversarial PE Reviewer (withholding worker rationalizations) routed back into the warm-cached Lead Engineer session, plus at most 1 verifier-gated clean-slate rescue if hard `[BLOCKER]` gates remain red.

## Ablation Feature Flags (`submission.yaml`)

All major subsystems can be toggled cleanly via environment variables for controlled ablations:
- `AEGIS_ENABLE_RECON`, `AEGIS_ENABLE_VISION`, `AEGIS_ENABLE_AUDIT`, `AEGIS_ENABLE_SERVE_TOOLS`
- `AEGIS_ENABLE_VERIFIER`, `AEGIS_BLIND_VERIFIER`, `AEGIS_SELECTIVE_RETRY`
- `AEGIS_USE_NATIVE_GEMINI`, `AEGIS_REASONING_EFFORT`, `AEGIS_VERIFY_EFFORT`
- `AEGIS_MAX_OUTPUT_TOKENS`, `AEGIS_COMPACT_AT_TOKENS`, `AEGIS_MAX_ACTIVE_IMAGES`

## License

Apache License 2.0 (see `LICENSE`).
