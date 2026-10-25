# tests.fetch

Behavioral tests for the raw mirror and import channel. Fixtures must be synthetic or sanitized; tests must not perform network access. Mirror ordering tests pin the snapshot write properties and should fail when the ordering comparisons are reversed.
