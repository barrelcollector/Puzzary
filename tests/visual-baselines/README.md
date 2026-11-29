# Approved visual baselines

These PNGs are reviewed reference images for the deterministic responsive
visual smoke suite. Update them only through the documented command in
`docs/visual-regression-testing.md`, inspect every image, and rerun the suite
without the update flag before committing.

The full matrix still captures every configured route and viewport and applies
structural layout checks. Pixel comparison is intentionally limited to the
canonical desktop and phone baselines so the repository remains small and the
scheduled job remains maintainable. Browser text rasterization differs by
operating system, so `linux/` contains the GitHub Actions references and
`windows/` contains local Windows references. The runner selects the matching
platform directory automatically.
