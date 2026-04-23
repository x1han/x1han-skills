# Gate 0A: Read Results And Extract Story

Input: a manuscript containing a `Results` section.

Actions:
- read `Results` as narrative source truth
- extract principal findings
- extract biological modules
- extract method or technology modules
- extract limitations or scope boundaries
- save `artifacts/stage0/narrative_modules.tsv`

PASS only if the story modules are saved and traceable to the original `Results`.

FAIL if no `Results` section exists or the extracted narrative is generic boilerplate rather than results-derived.
