-- opencode 2.4.2 session import/export round-trip, with split parts and
-- an inline suffix as read by session/history.ts:withParts. Times and paths
-- are fixed. These are the producer columns relevant to siftd.
CREATE TABLE session_v2 (id TEXT PRIMARY KEY, directory TEXT, parent_id TEXT, fork_session_id TEXT,
    time_created INTEGER, time_updated INTEGER);
CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER,
    time_created INTEGER, time_updated INTEGER, data TEXT);
CREATE TABLE session_part (message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT, call_id TEXT,
    time_created INTEGER, time_updated INTEGER, data TEXT, PRIMARY KEY(message_id,ordinal));

INSERT INTO session_v2 VALUES (
    'ses_v2_reader', '/example/project', NULL, NULL, 1770000000000, 1770000000005);

INSERT INTO session_message VALUES (
    'msg_prompt_v2', 'ses_v2_reader', 'user', 1, 1770000000000, 1770000000005, '{"time":{"created":1770000000000},"text":"Read the notes."}');

INSERT INTO session_message VALUES (
    'msg_response_v2', 'ses_v2_reader', 'assistant', 2, 1770000000000, 1770000000005, '{"time":{"created":1770000000000,"completed":1770000000005},"agent":"build","model":{"id":"example-v2","providerID":"local"},"content":[{"type":"tool","id":"call-2","name":"shell","state":{"status":"completed","input":{"command":"pwd"},"content":[{"type":"text","text":"done"}]},"time":{"created":1770000000000,"completed":1770000000003}}],"finish":"stop","cost":0,"tokens":{"input":7,"output":3,"reasoning":2,"cache":{"read":11,"write":5}}}');

INSERT INTO session_part VALUES (
    'msg_response_v2', 'ses_v2_reader', 0, 'text', NULL, 1770000000000, 1770000000005, '{"type":"text","text":"Looking."}');

INSERT INTO session_part VALUES (
    'msg_response_v2', 'ses_v2_reader', 1, 'tool', 'call-0', 1770000000000, 1770000000005, '{"type":"tool","id":"call-0","name":"shell","state":{"status":"completed","input":{"command":"ls"},"content":[{"type":"text","text":"done"}]},"time":{"created":1770000000000,"completed":1770000000003}}');

INSERT INTO session_part VALUES (
    'msg_response_v2', 'ses_v2_reader', 2, 'tool', 'call-1', 1770000000000, 1770000000005, '{"type":"tool","id":"call-1","name":"read","state":{"status":"completed","input":{"path":"notes"},"content":[{"type":"text","text":"done"}]},"time":{"created":1770000000000,"completed":1770000000003}}');
