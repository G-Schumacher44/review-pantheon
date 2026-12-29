# Writing in public repositories

Commit messages, branch names, pull requests, comments, issues, release notes and code comments in a public
repository are read by strangers, and they stay in the history. A hook checks for private names, paths, session
links and keys. These points are yours, because a script can't judge them.

- Write for someone who knows only this repository. Say what changed for its users, and why.
- Leave out how the work was done: agents, review rounds, session names, handoffs, internal nicknames and plans.
- Don't mention other projects, private repositories, employers or clients, or details someone could guess them from.
- A security hole that isn't fixed in a release yet doesn't belong in public. Ask before you write about one.
  Reviewing a change is different: there, report every problem you find, security problems included.
- State only what you checked. No sales talk, no jokes about people, no filler.
- Before you post, read the title, the text and the diff once as an outsider would.
- If the hook stops you, change the text. Don't reword a command to get past it.
