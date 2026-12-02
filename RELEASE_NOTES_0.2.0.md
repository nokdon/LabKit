# LabKit 0.2.0 release notes

LabKit runs Python studies locally and on existing Linux servers over SSH. A remote batch can finish after the client disconnects. Reconnection uses the original batch ID. Import verifies the frozen configuration, seed, original attempt, logs, artifacts and checkpoints before the results enter the local science store.

- Use the same experiment entrypoint across local execution and SSH. Select the backend through a named project profile.
- Monitor cached remote status, assigned devices, progress, checkpoints and synchronization in the local read-only dashboard.
- Qualify GPU placement with the PyTorch probe. It checks where the calculation ran and returns exact known results for two seeds.
- Vast.ai rentals and Modal Sandboxes are experimental. Local planning and provider fixture tests passed. Real provider GPU execution, charging and cleanup still require separate acceptance. The default spending authorization is zero.

Before upgrading an unfinished 0.2 development batch, use its original matching builds to finish and collect it. Use the same 0.2.0 wheel on both ends for new SSH batches. Published 0.1.0 receipts remain legacy evidence. A new execution from a historical configuration creates a separate, linked result.

[Start here](START_HERE.md) · [Release decisions](RELEASE_FINAL.md) · [Known limitations](KNOWN_LIMITATIONS.md)
