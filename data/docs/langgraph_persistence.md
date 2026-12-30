# LangGraph persistence

LangGraph checkpoints capture graph state at super-step boundaries. Every conversation uses a thread identifier, allowing the checkpointer to keep unrelated histories separate. A PostgreSQL saver makes those histories durable across application restarts.

A graph can resume from its latest checkpoint after an interruption or failure. It can also inspect older snapshots. Replaying an older checkpoint executes the downstream nodes again while retaining the state produced by earlier nodes.

Forking starts from an earlier checkpoint but first creates a state update. The original checkpoint remains unchanged, and execution continues on a new branch. This is useful for debugging alternative prompts, tool results, or human decisions.
