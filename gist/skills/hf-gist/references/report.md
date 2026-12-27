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
  Ordinary huggingface.co URLs work too. Private metadata is never fetched.
