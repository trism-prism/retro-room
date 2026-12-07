# Review drill

Questions a reviewer would ask on a 1-hour code-review call about this project. **Answer them out loud without AI and without the code open.** Then check against the code. Any you can't answer cleanly → read that code path until you can.

Agents: don't add answers to this file.

## Find your own code
1. Where is the WebSocket handshake rejected for a non-member? What close code is used, and why that one?
2. Show me the one function that decides whether a viewer can see a note's text. Name every caller.
3. Where does the board `seq` get incremented? Is there any write path that doesn't go through it?
4. Where is the vote budget enforced? Is it in the DB, in Python, or both?

## Hypotheticals
5. Two people vote at the same millisecond and each has one vote left. Walk me through both transactions. What's in `votes` and `board_members` afterwards?
6. One person double-clicks "vote" with one vote left. Same question. What changes if the second frame is a retry of the first (same `op_id`)?
7. The facilitator clicks "Start discussion" while three people are mid-vote. What does each of them see? Which of their votes persisted? Prove it.
8. A drags a note into group G while B drags the only other note out of G. Both drops land within 10 ms. What does each user see? What's in the DB?
9. The author edits a note in two tabs at once. What happens? Why not last-writer-wins here, when moves *are* last-writer-wins?
10. The server restarts with 2 minutes left on the timer. What does each client show during and after the restart?
11. A user's laptop clock is 4 minutes fast. What does their timer show? Where is that corrected?
12. B's laptop sleeps for 10 minutes during `write` and wakes up during `vote`. Step by step: what does B's client do?
13. One user is on a terrible connection and their socket send buffer fills up. What happens to the other 7 users' updates?
14. Two handlers commit seq 41 and 42. The broadcast for 42 is sent first. What happens on a client? What if 41 never arrives?
15. Someone logs out in one tab while another tab is mid-session on a board.
16. The facilitator steps back from `vote` to `group` and dissolves a group that had 4 votes on it. Where do those votes go?

## Line by line
17. Why does every op start with `UPDATE boards … RETURNING`, rather than `SELECT … FOR UPDATE`? Is there a difference?
18. What's your lock order? Show me a path that takes two row locks, and tell me what would happen if it took them in the opposite order.
19. Why persist before broadcast? Describe a concrete bug the opposite order would cause here.
20. Delete the `applied_ops` insert. Which test fails? What user-visible bug appears?
21. Why is the phase read inside the transaction and not from the in-memory room?
22. What blocks the event loop in your server, if anything? Where is password hashing run, and why?

## Tradeoffs
23. Why a global per-board `seq` with gap detection instead of per-object versions? What does it cost you?
24. Why not OT or CRDT? When would you reach for one?
25. Every op on a board is serialized behind one row lock. What's the throughput ceiling, and how would you measure it? What would you change first if it became a problem?
26. Why tombstones for notes instead of deleting rows?
27. Rooms live in memory. What breaks with two uvicorn workers? Sketch the `LISTEN/NOTIFY` fix and its failure modes.
28. Why is the timer's expiry display-only? What would auto-advancing require?
29. Where are you trusting the client? Where *must* you not?
