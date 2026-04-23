# Method Citations

Methods citations are attribution and reproducibility citations, not biological conclusion support.

Use method attribution when the manuscript actually used a named external method, tool, algorithm, database, reference resource, benchmark, or protocol and a journal-article citation exists.

Method attribution may rely on title, abstract, or publisher metadata only when that visible evidence identifies the cited resource. If the Methods sentence claims performance, superiority, benchmarking, error reduction, or specific behavior, run evidence-depth triage as a scientific evidence claim and require full text when needed.

Required method fields:

- `claim_type`: method or resource-specific category
- `support_state`: `method_attribution_supported`
- `evidence_depth_decision`: `method_metadata_sufficient`
- `cite_reason`: why this is the accepted citation for the used method or resource
- `evidence_span`: visible metadata, title, abstract, or full-text span identifying the resource
