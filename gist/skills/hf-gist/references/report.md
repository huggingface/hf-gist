# A short evaluation report

Use actual observations, units and denominators. The numbers below are
illustrative, not benchmark results. Start with the decision and explain
tradeoffs in text; don't make the reader infer them from a chart.

````markdown
Batch 4 cut median latency by **18 ms**. Batch 8 recovered little more
and used 40% more memory, so we recommend batch 4 for this workload.

:::metrics
Median latency | 42 ms | -18 ms
Peak memory | 5 GiB | +1 GiB
Runs per setting | 30
:::

## Latency by batch size

```chart
{"type":"bar","title":"Median latency (ms)","labels":["1","4","8"],"series":[{"name":"Candidate","values":[60,42,41]}]}
```

| Batch size | Peak memory | Median latency |
| ---: | ---: | ---: |
| 1 | 4 GiB | 60 ms |
| 4 | 5 GiB | 42 ms |
| 8 | 7 GiB | 41 ms |

## Method

We warmed up each setting, then measured the same inputs on one GPU.
See [raw measurements](timings.csv) for individual trials.
````

Attach `timings.csv` or omit that link. Include hardware, software versions,
input lengths and pinned revisions where available. Don't claim significance
from a single run.

- Metrics: up to 12 lines of `Label | Value | optional delta`, no header.
- Charts: strict JSON, no trailing commas; `type` is `bar` or `line`. Use
  `line` for ordered steps. Provide 1–60 string labels and 1–6 named series,
  one finite number per label per series. Put units in the optional title.
  Keep the JSON under 32,768 characters. No JavaScript or raw HTML.
- Prefer `hf://` for Hub metadata previews, as a visible URI or named link:
  `[model](hf://models/ORG/MODEL)`, `hf://datasets/ORG/DATASET`,
  `[demo](hf://spaces/ORG/SPACE)` or `[artifacts](hf://buckets/ORG/BUCKET)`.
  Cite papers with `hf://papers/2405.02730` and collections with
  `hf://collections/owner/slug`. Ordinary huggingface.co URLs work too.
  Previews show current public metadata, not a historical snapshot.
  To reference a PR, use `hf://models/ORG/MODEL@refs/pr/10/README.md`;
  for reproducibility, prefer a commit hash.


## Dataset rows

For a small public sample, call `hf_gist_dataset_rows(dataset="hf://datasets/org/repo",
config=..., split=..., length=3, columns=[...])`. Omit config/split to discover
defaults. Keep to a few rows and selected columns (max 10 rows, 8 columns).
Main branch only. Check `truncated` before quoting cells; `nextOffset` may be
present. Include config, split and offset when pasting rows into a Markdown
table: the table is a **frozen sample**, not a live query. To let readers look
up current public rows, include a dataset link; its info card has **Preview
rows** when the Dataset Viewer is available. To point to a row in the public Viewer,
use a stable Hub link such as
`https://huggingface.co/datasets/org/repo/viewer/config/split?row=N`.
Append `?row=<offset>` to the result's `url` to link a specific row.
Avoid embedding temporary Viewer asset URLs.
