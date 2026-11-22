# Global Development Rules

Generated from repeated devline events. Mandatory rules have appeared at least three times.

- `REVIEW|persistence_capability_bypass|filesystem persistence capability bypass` — A sealed input is insufficient when packet and index writes retain a raw-path escape. (resolution: define admission-gated FD-only writer)

## Disk growth and verified recovery

Measure the APFS Data volume's available bytes at the start, at each batch boundary and at the end of a long evaluation, benchmark or cleanup. Record time, volume, projected remaining growth, staging headroom and actual free bytes. Record VM volume and swap separately when investigating unexpected growth. Record unavailable probes as unknown. Keep the 5 GB floor and any higher task-specific admission threshold after projected growth and staging. Stop new work if the budget fails.

Count APFS clone-shared blocks once. Use verified private allocation changes for per-file recovery and report the observed volume delta separately. Directory totals, identical hashes and logical file sizes alone cannot establish reclaimed space. Attribute historical growth only between comparable observations.

Compact closed evidence only. Before staging, check the remaining free-space budget. Before replacing an original or removing a verified tape, check identities, verify the staged or existing counterpart by SHA-256, and persist the verification journal. Keep conflicting files, skip already-shared copies, and preserve paths needed by readers. Protect active jobs, original inputs, held-out material, application data and VM images. Clean regenerable caches only after identifying their owner and checking for active use.
