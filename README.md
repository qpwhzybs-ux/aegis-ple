# Aegis-PLE v3.1 — Dual-Container Physical-Engineering Agent Harness

**Aegis-PLE v3.1** is a clean-room, Apache-2.0 licensed autonomous agent harness built for **Google - Agent Harness on Physical-Engineering's Last Exam (PLE)** (`model_api: google-cloud/gemini-4-neon`).

## Architectural Pillars (100% Domain-General, Zero Task Hardcoding)

1. **Frozen-Prefix Native Gemini Transport (`llm.py`)**
   - Speaks native Gemini `generateContent` / `streamGenerateContent` via `google-genai` (`GOOGLE_GEMINI_BASE_URL`) on Gemini models, with a hardened OpenAI Chat Completions / Responses API path for Claude, GLM, GPT-OSS, Gemma, and Llama models.
   - Replays returned model `Part` objects verbatim for lossless `thought_signature` preservation across parallel tool calls and implements a 240s per-chunk streaming idle timeout raising retryable `StreamCut`.
   - Keeps `system_instruction`, `tools[]`, and `thinking_level` byte-frozen from Turn 1 to completion and pins `AEGIS_MAX_ACTIVE_IMAGES=120` (preventing mid-trajectory visual eviction from invalidating the KV prefix), achieving **92.6% token-weighted KV-cache hit rate** and an **82.0% reduction in projected Stage-2 Gemini 4 Neon cost** (\$15.60 → \$2.81/task).
   - Uses a 65,536-token output ceiling, ingestion-time output offloading (`>32 KB` saved to `/tmp/.ple_harness/obs/`), and 620K-token milestone compaction.
2. **Dual-Container Serve-Side Deterministic Engineering Workbench (`aegis_eng.py`, `tools.py`)**
   - Exposes `serve_python` inside `/opt/harness/venv` (2 CPUs, 4 GB RAM, `OPENBLAS_NUM_THREADS=2`, `OMP_NUM_THREADS=2`, `MALLOC_ARENA_MAX=2`) with `numpy`, `scipy`, `pandas`, `ortools` (CP-SAT/MILP), `pulp`, `pint`, `sympy`, `networkx`, `ifcopenshell`, `ifcclash`, `trimesh`, `rtree`, `shapely`, `ezdxf`, `formualizer`, `wolfxl`, `openpyxl`, `pymupdf`, `pdfplumber`, `matplotlib`, and `python-docx`.
   - **Zero-LibreOffice Rust Excel Recalculation & 6-Invariant Auditor (`formualizer` + `wolfxl`):** Evaluates 400+ Excel formulas, writes cached values back into workbooks and nested `.zip` archives (`data_only=True` never sees `None`), and checks formula errors, circular references, hardcoded overrides, external links, and text-stored numbers.
   - **OOM-Safe Isolated IFC4 & 3D MEP Clash/Connectivity Auditor + Orthogonal A\* Router:** Runs single-threaded `ifcopenshell.geom.iterator` (`permissive-shape-reuse=True`, `use-world-coords=False`) inside a spawned subprocess with `rtree` 3D broadphase, per-class Z-elevation bands, per-service `networkx` connectivity, cross-service minimum 3D/XY/Z separation warnings (`<300 mm`), 2D XY/XZ PNG renders, and a clearance-inflated 3D orthogonal A\* router (`aegis_eng.route_3d_mep`).
   - **Unit-Safe Engineering Registry (`pint`) & Template Schema Mirroring:** Catches unit-conflation errors (`psf` vs `plf`, `mm` vs `ft`, `kW` vs `kVA`, percentage scaling) and cross-deliverable numerical discrepancies.
3. **Zero-Token Pre-Flight Recon, Gridded Drawing Reader & Progressive MCP Bridge (`recon.py`, `tools.py`)**
   - `recon.py` filters out `/app/tools` runtime noise on MCP World tasks, prioritizes `/filesystem`, previews template workbook schemas/number formats at zero token cost, and flags engineering drawing PDFs for mandatory visual inspection.
   - `index_pdf` + `render_pdf` pair zero-vision-token vector indexing with 4×4 `A1`–`D4` coordinate-gridded overviews and 260–300 DPI zooms + co-registered vector text.
   - Static `mcp_find` + `mcp_call` progressive discovery keeps tool schemas fixed and enforces correspondence-first sweeping on workplace apps (Mail, Calendar, OpenProject, Nextcloud, Wiki.js, MySQL).
4. **Contract-First Verification & Physically Blinded Adversarial PE Reviewer (`harness.py`, `verifier.py`, `prompts.py`)**
   - Enforces upfront `/tmp/.ple_harness/verify_task_contract.py` synthesis with SHA-256 tamper monitoring and a Two-Phase `G = 1` Feasibility Lock → `O'` Mathematical Optimization protocol.
   - Isolates newly created workspace `.py`/`.sh` scripts from the candidate deliverable manifest and runs a fresh-context, physically blinded Adversarial PE Reviewer (`≤16` batched turns, Mandatory Drawing Vision Gate, never seeing worker rationalizations or scratch code).
   - Routes concrete `[BLOCKER]`/`[MAJOR]` checklists back into the warm-cached Lead Engineer session for up to 2 bounded fix rounds (+1 clean-slate rescue if hard gates remain red).

## Public Dev-Set Summary (29 / 29 Tasks Graded)

Evaluated locally across all 29 public dev tasks under a strict €30 (\$30.12 logged) total API budget:

| Evaluation Tier | Tasks | Mean Score (95% Bootstrap CI) | Mean Actual Cost | Projected Neon Cost | Mean KV-Cache Hit |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `gemini-3.5-flash-lite` | 17 | 0.1440 [0.0776, 0.2375] | \$0.17 / task | \$1.48 / task | 88.6% |
| `gemini-3.8-flash` | 11 | 0.3260 [0.2074, 0.4803] | \$1.47 / task | \$4.69 / task | 92.0% |
| **Live `gemini-4-neon`** | **1** | **0.5652** (`engineers-estimate-check`) | **\$5.04** | **\$4.59** | **92.8%** |
| **All 29 Dev Tasks (Combined)** | **29** | **0.2276** [0.1529, 0.3159] *(26/29 non-zero)* | \$0.69 / task | **\$2.81 / task** *(vs \$15.60 uncached, −82.0%)* | **92.6% tok-weighted** |

- **Top Dev Scores:** `data-center-site-model` **1.0000** (`3.8-flash`), `solar-witness-test-package` **0.7463** (`3.5-flash-lite`, \$0.12), `engineers-estimate-check` **0.5652** (live `4-neon`, +21.7 pts over `3.8-flash` on the same harness), `fire-test-validation-memo` **0.3942**, `landscape-sheet-revision` **0.3636**, `frame-extension-method` **0.3449**, `heat-rejection-life-cycle-cost` **0.3214**.

## Ablation Feature Flags (`submission.yaml`)

All major subsystems are controlled via environment variables for reproducible ablations:
- `AEGIS_ENABLE_RECON`, `AEGIS_ENABLE_VISION`, `AEGIS_ENABLE_AUDIT`, `AEGIS_ENABLE_SERVE_TOOLS`
- `AEGIS_ENABLE_VERIFIER`, `AEGIS_BLIND_VERIFIER`, `AEGIS_SELECTIVE_RETRY`
- `AEGIS_USE_NATIVE_GEMINI`, `AEGIS_REASONING_EFFORT`, `AEGIS_VERIFY_EFFORT`
- `AEGIS_MAX_OUTPUT_TOKENS`, `AEGIS_COMPACT_AT_TOKENS`, `AEGIS_MAX_ACTIVE_IMAGES`

## License

Apache License 2.0 (see [`LICENSE`](LICENSE)).
