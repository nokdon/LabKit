# disk_area

Estimate pi by counting uniform samples inside a quarter circle.

Planned in batch 8. Selected 8. States {&#x27;SUCCEEDED&#x27;: 8}.

| Source run | Seed | State | Parameters | Git commit | Python | Failure |
| --- | --- | --- | --- | --- | --- | --- |
| 2e40b7dbeaa44154b2c9777ee526050b | 11 | SUCCEEDED | {&quot;sample_size&quot;: 1000} | unavailable | 3.13.7 |  |
| fa703aa7543d467e93af907a2eb73aa2 | 23 | SUCCEEDED | {&quot;sample_size&quot;: 1000} | unavailable | 3.13.7 |  |
| 77db319ec6ea4fc6927dd9379e0d6cee | 37 | SUCCEEDED | {&quot;sample_size&quot;: 1000} | unavailable | 3.13.7 |  |
| c7dc8159b4c54c97b11ad666001c5616 | 41 | SUCCEEDED | {&quot;sample_size&quot;: 1000} | unavailable | 3.13.7 |  |
| f1af80c2df6448a8b2f69782e8a08476 | 11 | SUCCEEDED | {&quot;sample_size&quot;: 10000} | unavailable | 3.13.7 |  |
| a7ba576ed3ed48938922bfc32b6cc2e1 | 23 | SUCCEEDED | {&quot;sample_size&quot;: 10000} | unavailable | 3.13.7 |  |
| 7ed17a38116f47cfb8212539cadb872c | 37 | SUCCEEDED | {&quot;sample_size&quot;: 10000} | unavailable | 3.13.7 |  |
| 2a65407801434ae69e703a8bfd2614aa | 41 | SUCCEEDED | {&quot;sample_size&quot;: 10000} | unavailable | 3.13.7 |  |

Last recorded observation per metric and attempt.

| Source run | Attempt | Attempt state | Metric | Step | Value |
| --- | --- | --- | --- | --- | --- |
| 2e40b7dbeaa44154b2c9777ee526050b | 1 | SUCCEEDED | area | 1000 | 3.156 |
| fa703aa7543d467e93af907a2eb73aa2 | 1 | SUCCEEDED | area | 1000 | 3.184 |
| 77db319ec6ea4fc6927dd9379e0d6cee | 1 | SUCCEEDED | area | 1000 | 3.172 |
| c7dc8159b4c54c97b11ad666001c5616 | 1 | SUCCEEDED | area | 1000 | 3.048 |
| f1af80c2df6448a8b2f69782e8a08476 | 1 | SUCCEEDED | area | 10000 | 3.1376 |
| a7ba576ed3ed48938922bfc32b6cc2e1 | 1 | SUCCEEDED | area | 10000 | 3.1368 |
| 7ed17a38116f47cfb8212539cadb872c | 1 | SUCCEEDED | area | 10000 | 3.1464 |
| 2a65407801434ae69e703a8bfd2614aa | 1 | SUCCEEDED | area | 10000 | 3.1288 |

Selected metric area, step last.
Parameters {&#x27;sample_size&#x27;: 1000}. Methodology {&#x27;methods&#x27;: [&#x27;mean&#x27;, &#x27;t_ci&#x27;], &#x27;missing&#x27;: &#x27;error&#x27;, &#x27;confidence&#x27;: 0.95}.

| Method | Estimate | Used | Missing | Unavailable reason |
| --- | --- | --- | --- | --- |
| mean | 3.14 | 4 | 0 |  |
| t_ci | [3.040713115503338, 3.2392868844966625] | 4 | 0 |  |

Parameters {&#x27;sample_size&#x27;: 10000}. Methodology {&#x27;methods&#x27;: [&#x27;mean&#x27;, &#x27;t_ci&#x27;], &#x27;missing&#x27;: &#x27;error&#x27;, &#x27;confidence&#x27;: 0.95}.

| Method | Estimate | Used | Missing | Unavailable reason |
| --- | --- | --- | --- | --- |
| mean | 3.1374 | 4 | 0 |  |
| t_ci | [3.12594908823664, 3.14885091176336] | 4 | 0 |  |


[Figure](area.svg) · SHA-256 0d7facbdc1578bc3108c64c567bd59e95b38e5a7d1df75d60af6e924c6d9b877

Only recorded observations and captured environment fields are available. No imputation or smoothing.
