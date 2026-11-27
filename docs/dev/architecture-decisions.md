# Architecture decisions

## 1. Persist the statistics projection used by JSON consumers

The cache writer and serialization.stats.serialize_stats built the same nested
object field for field. The writer now adds only its freshness envelope. The value types and encoder live in domain/stats.py so the cache writer and
public JSON formatter can import them independently. Existing API and serializer
import paths retain the same objects. A new cache schema or generic dataclass
converter would add a second contract to cover. The cache test reads the file
and compares its payload with the public projection.

## 2. Route live follow through the existing peek API

The CLI used the API for detail mode but reached through to the backend for the
same read in follow mode. The API now exports the backend's event, encoder and
follow function directly. It already exports the error type. Keeping their
identity preserves exception handling and event callbacks. A second streaming
interface would give callers another event representation to translate.

## 3. Invert the doctor registry dependency

Every built-in check previously imported its runtime context and result types
from the registry that imported the check. Moving those types and their
connection lifecycle to doctor/contract.py removes the only cycle of explicit
eager module imports. Lazy-loading the registry instead would preserve the
dependency and make import order harder to exercise. The existing module paths
still export identical class objects, and the registry still defines order and
membership. The import manifest now resolves relative and package-root imports.
A topological sort checks eager modules and permitted layer directions.
