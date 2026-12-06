"""Database access for core. Each function runs inside the caller's transaction
unless it says otherwise, so a mutation and its outbox event commit together."""
