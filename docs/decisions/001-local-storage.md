# ADR 1 · Local execution and storage

Accepted. A local Python process launches trusted scripts. Use SQLite transactions for competing claims and state changes. Keep large payloads outside the database. A new numbered attempt preserves previous logs and outputs. A linked reproduction receives a new run ID. This arrangement supports inspection with SQLite and ordinary file tools, and it avoids coordinating two lifecycle databases.

Each project is one scheduling domain. Local disk, Linux process semantics and a private project directory are operating requirements. Back up the entire quiescent project including its database. SSH can be used manually to run the same CLI on a server. A future remote backend needs its own reconciliation and cleanup protocol before it can share the user interface.

A rollback journal supports the short, infrequent writer transactions while metric streams avoid the database hot path. The detached per-attempt supervisor and launch gate add startup cost but separate loss of a terminal or drainer from loss of execution evidence. Avoid running multiple active copies of one queue under different PID namespaces.
