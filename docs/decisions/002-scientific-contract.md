# ADR 2 · Explicit experimental design

Accepted. A restricted YAML document describes a deterministic Cartesian product or a list of complete parameter overrides. JSON stores the resolved settings. Algorithms receive ordinary values and an integer seed. No objective function, adaptive optimizer, implicit framework seed, default hypothesis test or run ranking is part of execution.

Use a separate analysis layer with an explicit metric, observation rule and statistical methods. Preserve denominators, missing outcomes and run IDs. Scientific computation and plotting dependencies load only when needed.
