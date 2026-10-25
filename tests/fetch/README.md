# tests.fetch

Behavioral tests for the raw mirror and import channel. Fixtures must be synthetic or sanitized; tests must not perform network access. Snapshot tests pin instant ordering, origin tie ranking, byte-preserving no-write, and provider mapping order. Log tests pin idempotent union and monotonic history across rolling windows. The ordering/union witnesses must fail when their comparisons are reversed.
