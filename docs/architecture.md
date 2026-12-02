# Architecture and trust boundaries

## Components

| Path | Responsibility |
| --- | --- |
| `runtime/` | Native source inventory, evidence and bounds |
| `hierarchy/` | Native hierarchy projection and packaging |
| `semantic/` | Supported semantic extraction |
| `service/` | Native read-only HTTP reader |
| `control/github.py`, `control/anonymous_git.py` | Bounded public GitHub acquisition |
| `control/store.py`, `control/worker.py` | Durable crawl admission, leases, retries and resource limits |
| `control/publication.py`, `deploy/` | Collection validation and atomic publication |
| `book/`, `control/book_worker.py` | Optional AI planning, writing, review, repair and live book publication |
| `control/engagement.py` | Browser reactions, comments, view buckets and share actions |
| `web/src/` | React library, reading view, atlas and source inspector |
| `tools/` | Portable build, sample initialization, checks and single-host launcher |

The native service serves immutable source collections. Python owns mutation, background work and guest engagement. Browser request handlers do not run a source repository's code.

## Evidence and limitations

A commit identifies the acquired Git tree. Inventory hashes identify the served file bytes. The hierarchy records supported declarations and structural relationships. Source links and checked spans let a reader inspect the exact supporting bytes.

These checks establish identity and bounds. They do not establish program correctness, prove every runtime call relationship, or certify AI explanations. Unsupported languages and constructs may have file coverage without deeper semantic analysis. A source snapshot can become stale after the upstream repository changes. Generated books can contain errors even when their citations are valid.

The native scanner excludes symbolic links, Git submodules and unsupported special tree entries from served source; exclusion records remain in the inventory. Public acquisition fixes the GitHub host and repository, strips identity headers and refuses redirects. Resource limits cover fetch size, work size, time and process memory. Only public GitHub repositories are supported by the anonymous crawl form.

## AI pipeline

Atlas generation works without an AI API key. With the book worker enabled, a pinned snapshot enters a durable book queue. The writer starts with the project's purpose, the result it gives people, and the ideas that make that result possible. It draws a small map of the main responsibilities. A separate source review checks each responsibility and handoff before the map can guide the outline. The outline begins with the whole system and uses later chapters to answer the questions that overview raises. An independent editor checks the questions and reading order before drafting begins.

Each chapter explains the idea in ordinary words, shows how this project implements it, and says what an important design choice makes possible. Short examples, diagrams, and pinned excerpts serve specific explanations. The guide is written so readers can understand the project with the repository closed.

The default direct provider integration is MiniMax; a configured authenticated text proxy is also supported. Images use a separate image credential when a text proxy is used. Network availability, model access, provider cost and generated quality belong to the operator. Tests use controlled provider responses and do not demonstrate a live provider account's behavior.

### Editorial sign-off

Readers can watch the book take shape as the writer saves draft chapters, revisions, and illustrations. Chapters stay readable during revision, and the page shows whether the book is a draft, paused, or complete. The writer stores its research and review receipts in a private checkpoint.

A separate editorial pass checks the opening and each chapter. Approval requires a quote from the current draft for each criterion, plus a pinned excerpt for checks that require source evidence. A whole-guide reader then checks whether the finished text teaches the project's purpose, how its main parts fit, and why a design choice matters. Gaps in the prose go back for revision. Gaps in the questions or reading order go back to planning. A change to the text or its reading context triggers another review. The worker revalidates the book's excerpts against the pinned snapshot before marking the edition complete. Fresh runs use these gates. Older checkpoints keep their original workflow.

The worker saves review and repair progress between work slices. If it reaches the repair limit with open findings, it pauses with the draft saved. Provider failures use the worker's retry policy.

## Reader data

Reactions and comments use an opaque HttpOnly, Secure, SameSite=Lax cookie. A star is saved in that browser rather than in a portable user account. Likes and stars are idempotent. A guest can remove their own comments from the same browser. Display names do not verify someone's identity. Comments are plain text and public.

Views count browser activity in time buckets; recognized automation is excluded. Shares count successful native-share or copy actions, which do not prove a link was posted elsewhere. These are product counters, not unique-person analytics. The SQLite files contain guest identifiers and comment data and must remain private.

## Portable versus hosted

`tools/serve.py` runs the reader, guest API and crawl worker on one machine. It watches atomic collection changes and restarts the native reader. A failed activation restores the previous collection. The optional account bridge remains an adapter; the portable default uses guest mode and does not require a Koa login.

The portable release excludes private deployment supervision, host topology, credentials, production databases, generated customer/source collections and private operational history. It includes the native source, browser source and queue/book/engagement implementation required for a standalone instance.
