# Publication review in two passes

This checklist adapts Rougier, Droettboom and Bourne (2014), [Ten Simple Rules for Better Figures](https://doi.org/10.1371/journal.pcbi.1003833), [PubMed 25210732](https://pubmed.ncbi.nlm.nih.gov/25210732/). The examples, tolerances and automation below are local engineering decisions. The paper makes no runtime claim. Use this local checklist without a web lookup on routine jobs.

## Decide once before plotting

| Rule | Decision to record | Practical consequence |
|---|---|---|
| 1 | Who will read it? | Define nonstandard abbreviations for that audience. |
| 2 | What should the reader compare? | Put matched cases alongside one another and state the comparison in the caption. |
| 3 | Where will it appear? | Set final print dimensions or projection conditions before choosing label size. |
| 4 | What needs the caption? | Preserve group definitions, sample units, intervals, statistics and exceptions. Move detail only if a corresponding caption is available. |
| 5 | Which defaults need changing? | Inspect axis limits, log bases, ordering, tick density, linewidth and clipping. |
| 10 | What is the simplest reliable tool? | Prefer an available plotting program. Reuse native PDF panels when the request concerns placement. |

## Review the final proof

| Rule | Evidence to inspect |
|---|---|
| 6 | Keep group colours consistent. Compare printed and greyscale views. Add shape or dash cues when colour is insufficient. Match each legend mark to the plot. |
| 7 | Check the actual axis limits, units, mapping and direction against the source. A scale break or omission requires an explicit explanation. Compare original and exported values and salient features. |
| 8 | Remove repeated captions, decorative strokes and redundant keys only when interpretation is preserved. Check that light guide lines remain visible. |
| 9 | Prefer legible evidence when visual symmetry conflicts with truthful comparison. If a label or number is ambiguous, retain it and flag for review. |

An optional recipe review object records audience, message, medium, caption, comparison and colour decisions. Missing notes are advisory. Machine checks can locate a tick, measure an axis and test text retention. They cannot infer whether the comparison, statistics, clinical meaning or caption are correct.
