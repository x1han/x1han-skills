# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "pikepdf>=10.0",
#   "PyMuPDF>=1.24",
#   "fonttools>=4.50",
#   "pyyaml>=6.0",
#   "numpy>=1.26",
#   "pillow>=10.0",
#   "pycairo>=1.25",
# ]
# ///
"""End-to-end NTFS-junction transparency tests for the `reflow-panel` chain.

The full `reflow-panel` -> probe -> build -> `run_gate` pipeline is run four
times against the SAME physical directories:

  0. baseline          -- skill, scratch root and input PDF directory all real
  1. skill junction    -- the skill directory reached through `mklink /J`
  2. scratch junction  -- the scratch root reached through `mklink /J`
  3. input junction    -- the input PDF directory reached through `mklink /J`

and the produced PDFs are asserted byte-identical across the four runs.

OPT-IN.  This test needs a caller-supplied reflow spec whose `source_pdf` the
read-only probe reports SUPPORTED, plus `mklink /J`, so it skips unless
`REFLOW_JUNCTION_SPEC` points at such a spec:

    REFLOW_JUNCTION_SPEC=/path/to/spec.json uv run tests/test_reflow_junction.py

Two deliberate, documented normalisations:

* **`SOURCE_DATE_EPOCH` is still pinned, but it is now redundant.**  The engine
  opens the source face with `TTFont(ttf_path, recalcTimestamp=False)`, so
  `head.modified` is no longer stamped with the wall clock and
  `r06_layer3.subset_tag` (which hashes the subsetted TTF bytes and feeds
  `/BaseFont`) is stable across runs.  The variable is kept as the standard
  reproducible-builds control; it changes nothing about the tool's logic and the
  byte-identity assertions below no longer depend on it.

* **The PDF `/ID` array is still normalised before hashing, and the
  normalisation is still REQUIRED.**  `r07_emit.write_pdf` now saves with
  `deterministic_id=True`, so `panel_reflow.pdf` - the engine's own output - is
  byte-identical across runs with no normalisation at all.  `panel_reflow.gated.pdf`
  is a DIFFERENT artefact: it is written by the skill's `atomic_save_pdf`, which
  does not pass `deterministic_id`, so its `/ID` is still random on every save.
  The normalisation therefore stays, and the assertions below remain correct for
  both files; it is simply no longer true that the engine output "cannot be made
  deterministic without editing shipped code".

`r08_audit.build_audit` writes the FULL spec -- including `source_pdf`,
`output_pdf` and `audit_json` -- into the audit JSON BY DESIGN, so the
"no absolute-path leakage" assertion is scoped to the PDF, never to the audit
JSON.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_SKILL = os.path.dirname(_HERE)
_SCRIPTS = os.path.join(_SKILL, "scripts")

#: Reproducible-builds control.  Redundant since the engine pins
#: `head.modified` (`TTFont(..., recalcTimestamp=False)`), kept as belt and
#: braces: the byte-identity assertions no longer depend on it.
SOURCE_DATE_EPOCH = "1700000000"

_ID_RE = re.compile(rb"/ID\s*\[[^\]]*\]")
#: A Windows drive-letter path (`X:\...` / `X:/...`).  The tail is restricted to
#: path-ish bytes so a random binary run inside a Flate stream cannot match.
_ABS_PATH_RE = re.compile(rb"[A-Za-z]:[\\/][A-Za-z0-9._\\/-]{2,200}")


def _norm_id(raw: bytes) -> bytes:
    return _ID_RE.sub(b"/ID[<NORM>]", raw)


def _mklink_junction(link: str, target: str) -> None:
    # `mklink` echoes its success line in the console codepage (often GBK on a
    # zh-CN host), so decoding must never be able to fail.
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", link, target],
        check=True, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )


def _rmdir_junction(path: str) -> None:
    # A junction is removed with `rmdir`, never `shutil.rmtree` (which would
    # follow the reparse point and delete the TARGET's contents).
    if os.path.lexists(path):
        subprocess.run(
            ["cmd", "/c", "rmdir", path], capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )


class ReflowJunctionEndToEnd(unittest.TestCase):
    """Run the whole chain through each junction once, then compare."""

    #: filled by `setUpClass`; `tag -> {report, artefacts, spec, out_pdf, source_pdf}`
    runs: dict = {}
    root: str = ""
    scratch_real: str = ""
    link_skill: str = ""
    link_scratch: str = ""
    link_input: str = ""
    base_spec: dict = {}
    _tmp = None

    @classmethod
    def setUpClass(cls) -> None:
        spec_env = os.environ.get("REFLOW_JUNCTION_SPEC")
        if not spec_env:
            raise unittest.SkipTest(
                "set REFLOW_JUNCTION_SPEC to a reflow spec whose source_pdf the "
                "probe reports SUPPORTED"
            )
        if not os.path.isfile(spec_env):
            raise unittest.SkipTest(f"REFLOW_JUNCTION_SPEC not found: {spec_env}")
        if os.name != "nt":
            raise unittest.SkipTest("NTFS junctions are Windows-only")
        with open(spec_env, "r", encoding="utf-8") as fh:
            cls.base_spec = json.load(fh)

        cls._tmp = tempfile.TemporaryDirectory(prefix="rf_junction_")
        cls.root = cls._tmp.name
        cls.scratch_real = os.path.join(cls.root, "scratch_real")
        os.makedirs(cls.scratch_real, exist_ok=True)
        cls.link_skill = os.path.join(cls.root, "link_skill")
        cls.link_scratch = os.path.join(cls.root, "link_scratch")
        cls.link_input = os.path.join(cls.root, "link_input")
        src_dir = os.path.dirname(os.path.abspath(cls.base_spec["source_pdf"]))
        try:
            _mklink_junction(cls.link_skill, _SKILL)
            _mklink_junction(cls.link_scratch, cls.scratch_real)
            _mklink_junction(cls.link_input, src_dir)
        except subprocess.CalledProcessError as exc:  # pragma: no cover
            raise unittest.SkipTest(f"mklink /J unavailable: {exc}") from exc

        src_real = os.path.abspath(cls.base_spec["source_pdf"])
        src_via_link = os.path.join(cls.link_input, os.path.basename(src_real))
        cls.runs = {
            "baseline": cls._run_variant(
                "baseline", skill=_SKILL, scratch=cls.scratch_real, source_pdf=src_real),
            "skill_junction": cls._run_variant(
                "skill_junction", skill=cls.link_skill, scratch=cls.scratch_real,
                source_pdf=src_real),
            "scratch_junction": cls._run_variant(
                "scratch_junction", skill=_SKILL, scratch=cls.link_scratch,
                source_pdf=src_real),
            "input_junction": cls._run_variant(
                "input_junction", skill=_SKILL, scratch=cls.scratch_real,
                source_pdf=src_via_link),
        }

    @classmethod
    def tearDownClass(cls) -> None:
        for link in (cls.link_skill, cls.link_scratch, cls.link_input):
            _rmdir_junction(link)
        if cls._tmp is not None:
            cls._tmp.cleanup()
            cls._tmp = None

    # ------------------------------------------------------------------ helpers
    @classmethod
    def _run_variant(cls, tag: str, *, skill: str, scratch: str, source_pdf: str) -> dict:
        """Run `reflow-panel` once and capture the artefacts it produced."""
        # Start from a clean scratch so `run_gate` never sees a previous run's
        # target (which would take a `_backup/` snapshot and change the payload).
        for name in os.listdir(cls.scratch_real):
            p = os.path.join(cls.scratch_real, name)
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
            else:
                os.remove(p)

        out_pdf = os.path.join(scratch, "panel_reflow.pdf")
        spec = dict(cls.base_spec)
        spec["output_pdf"] = out_pdf
        spec["scratch_root"] = scratch
        spec["source_pdf"] = source_pdf
        spec_path = os.path.join(cls.root, f"spec_{tag}.json")
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh, indent=2)

        rep_path = os.path.join(cls.root, f"rep_{tag}.json")
        script = os.path.join(skill, "scripts", "fig_preflight.py")
        env = dict(os.environ)
        env["SOURCE_DATE_EPOCH"] = SOURCE_DATE_EPOCH
        proc = subprocess.run(
            [sys.executable, script, "reflow-panel", "--spec", spec_path,
             "--output", rep_path],
            capture_output=True, text=True, env=env,
            # The engine prints non-ASCII (e.g. U+2212) through the Windows
            # console codepage; decoding must never be able to fail.
            encoding="utf-8", errors="replace",
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"variant {tag} failed (rc={proc.returncode}):\n"
                f"STDOUT:\n{proc.stdout[-4000:]}\nSTDERR:\n{proc.stderr[-4000:]}"
            )
        with open(rep_path, "r", encoding="utf-8") as fh:
            rep = json.load(fh)

        artefacts = {}
        for name in ("panel_reflow.pdf", "panel_reflow.gated.pdf",
                     "panel_reflow.pdf.reflow.json"):
            src = os.path.join(cls.scratch_real, name)
            if not os.path.isfile(src):
                raise AssertionError(f"variant {tag}: missing artefact {src}")
            with open(src, "rb") as fh:
                artefacts[name] = fh.read()
        return {"report": rep, "artefacts": artefacts, "spec": spec,
                "out_pdf": out_pdf, "source_pdf": source_pdf}

    # -------------------------------------------------------------------- tests
    def test_three_junction_runs_are_byte_identical(self) -> None:
        base = self.runs["baseline"]["artefacts"]
        for tag, run in self.runs.items():
            if tag == "baseline":
                continue
            for name in ("panel_reflow.pdf", "panel_reflow.gated.pdf"):
                a = _norm_id(base[name])
                b = _norm_id(run["artefacts"][name])
                self.assertEqual(
                    len(a), len(b),
                    f"{tag}/{name}: normalised lengths differ ({len(a)} vs {len(b)})",
                )
                self.assertEqual(
                    a, b,
                    f"{tag}/{name}: bytes differ outside the random PDF /ID array",
                )

    def test_only_the_random_pdf_id_differs_between_runs(self) -> None:
        """Prove the /ID normalisation is not hiding a real content change."""
        base = self.runs["baseline"]["artefacts"]
        for tag, run in self.runs.items():
            if tag == "baseline":
                continue
            for name in ("panel_reflow.pdf", "panel_reflow.gated.pdf"):
                raw_a = base[name]
                raw_b = run["artefacts"][name]
                self.assertEqual(
                    _norm_id(raw_a), _norm_id(raw_b),
                    f"{tag}/{name}: a difference survived /ID normalisation",
                )
                self.assertTrue(_ID_RE.findall(raw_a), f"{name}: no /ID array (baseline)")
                self.assertTrue(_ID_RE.findall(raw_b), f"{tag}/{name}: no /ID array")

    def test_no_absolute_path_leaks_into_the_pdf(self) -> None:
        """Scoped to the PDF.  The audit JSON carries the full spec by design."""
        for tag, run in self.runs.items():
            for name in ("panel_reflow.pdf", "panel_reflow.gated.pdf"):
                raw = run["artefacts"][name]
                hits = [m.group(0) for m in _ABS_PATH_RE.finditer(raw)]
                self.assertEqual(
                    hits, [],
                    f"{tag}/{name}: absolute path(s) leaked into the PDF: {hits[:4]}",
                )

    def test_audit_json_carries_the_run_paths_by_design(self) -> None:
        for tag, run in self.runs.items():
            audit = json.loads(run["artefacts"]["panel_reflow.pdf.reflow.json"].decode("utf-8"))
            spec = audit.get("spec") or {}
            self.assertEqual(
                os.path.normcase(str(spec.get("source_pdf", ""))),
                os.path.normcase(run["source_pdf"]),
                f"{tag}: audit JSON does not carry this run's source_pdf",
            )
            self.assertEqual(
                os.path.normcase(str(spec.get("output_pdf", ""))),
                os.path.normcase(run["out_pdf"]),
                f"{tag}: audit JSON does not carry this run's output_pdf",
            )

    def test_every_run_reaches_gate_committed(self) -> None:
        for tag, run in self.runs.items():
            rep = run["report"]
            self.assertEqual(rep["gate_decision"], "COMMITTED", tag)
            self.assertTrue(rep["committed"], tag)
            self.assertTrue(rep["probe"]["supported"], tag)
            self.assertEqual(rep["reflow"]["error_count"], 0, tag)

    def test_os_replace_is_transparent_across_a_junction(self) -> None:
        """`os.replace` inside a junction-reached directory is a same-directory
        rename, so the reparse point is transparent to it."""
        target_dir = self.link_scratch
        tmp = os.path.join(target_dir, ".replace_probe.tmp")
        dst = os.path.join(target_dir, "replace_probe.bin")
        payload = b"junction-replace-payload"
        with open(tmp, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, dst)
        self.assertTrue(os.path.isfile(dst))
        with open(dst, "rb") as fh:
            self.assertEqual(fh.read(), payload)
        # The same physical file is visible through the REAL path, and a rename
        # that mixes the junction spelling with the real spelling also works.
        self.assertTrue(os.path.isfile(os.path.join(self.scratch_real, "replace_probe.bin")))
        mixed = os.path.join(self.scratch_real, "replace_probe_mixed.bin")
        os.replace(dst, mixed)
        self.assertTrue(os.path.isfile(mixed))
        with open(os.path.join(target_dir, "replace_probe_mixed.bin"), "rb") as fh:
            self.assertEqual(fh.read(), payload)

    def test_spec_containment_check_does_not_resolve_reparse_points(self) -> None:
        """`r00_spec.validate` compares `normcase(abspath(...))`, which does NOT
        resolve reparse points.  Mixing the junction spelling of `output_pdf`
        with the real spelling of `scratch_root` is therefore REFUSED even
        though both name the same physical directory.  Fail-closed, but pinned
        here so the behaviour cannot change silently."""
        sys.path.insert(0, os.path.join(_SCRIPTS, "reflow"))
        import r00_spec as r00  # noqa: E402

        spec = dict(self.base_spec)
        spec["scratch_root"] = self.scratch_real
        spec["output_pdf"] = os.path.join(self.link_scratch, "mixed.pdf")
        with self.assertRaises(r00.SpecError) as ctx:
            r00.build_spec(spec)
        self.assertIn("output_pdf must live under scratch_root", str(ctx.exception))

        # The consistent spelling (both through the junction) is accepted.
        spec["scratch_root"] = self.link_scratch
        spec["output_pdf"] = os.path.join(self.link_scratch, "mixed.pdf")
        built = r00.build_spec(spec)
        self.assertEqual(
            os.path.normcase(built["scratch_root"]),
            os.path.normcase(self.link_scratch),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
