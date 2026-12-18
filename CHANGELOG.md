# Release notes

## 0.2.0

Full cutover now keeps the route lock through one additional live observation window by default. Set `promotion.fullTrafficWindows` to 1, 2 or 3. Recovery verifies the stable predictor before restoring traffic. The workflow deadline, termination grace and stalled-lock threshold increased to accommodate the extra monitoring.

Evaluation remains the default. Keep the prior baseline available until the release finishes. Review covered source and manifests only. Run the controller simulation and rehearse a full-load failure in an isolated namespace before enabling promotion.
