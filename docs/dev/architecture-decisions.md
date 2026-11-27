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
