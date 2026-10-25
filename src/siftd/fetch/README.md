# siftd.fetch

Acquisition writes provider payloads into the local raw mirror; it never opens the database. Provider modules declare a registry NAME and KIND and implement sniff/explode for explicit user imports. Keep pull/network and credential handling out of this initial import-only slice. The mirror is the durable source read by ordinary interface-v2 adapters.
