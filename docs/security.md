# Security

Reviewed on 2026-12-24, before the first public demo. The review read the code and ran the tests named here. Nobody outside the project has tested the system, and nothing has run on AWS yet.

## What a stranger can reach

| Surface | Without signing in | Protection |
|---|---|---|
| Web app | call page, privacy page | Staff pages and their API need a Google account on the owner's list |
| Gateway `/guest` | ask for a pass, delete a call by its id | Bot check and limits per address, below |
| Gateway `/webhooks` | WhatsApp and Razorpay events | Signature over the raw body, event id used once |
| Gateway `/staff`, `/internal` | nothing | Staff token, service token or signature. The load balancer answers `/internal` itself |
| Voice `/ws/*` | a call | `Origin` check; while the demo is public also a pass that works once |
| core, agent, mcp, n8n, Postgres, Redis | not reachable | Private addresses; each service accepts only the callers it knows |

## Gateway against the OWASP API Security Top 10 (2023)

[The list](https://owasp.org/API-Security/editions/2023/en/0x11-t10/). Tests are in `services/gateway/test` unless another path is given.

| Risk | How it is handled | Test | What remains |
|---|---|---|---|
| API1 Object-level authorization | Staff see every call of the one restaurant. A recording needs a token for that call and track that expires after five minutes. A guest deletes a call with its random 122-bit id | `staff-auth`, `guest` | Knowing a call id is enough to delete the call. The page shows it only to the guest, and it cannot be used to read anything |
| API2 Authentication | Staff: Google sign-in, then a short HS256 token checked for algorithm, issuer, audience, expiry and the email list on every request. Services: one token per caller, compared in constant time | `staff-auth` | Web and gateway share the signing secret |
| API3 Property-level authorization | zod schemas on input and on what core answers; the guest routes return a pass or an error code and nothing else | `guest` | |
| API4 Resource consumption | Body limits from 4 to 256 KB. Ten passes in ten minutes and ten deletions an hour per address, counted in Redis; if Redis is down the answer is no. One call per pass, three minutes per call, a few calls a day per code, one budget a day for everyone | `guest`, `services/core/tests/test_demo_access.py`, `services/voice/tests/test_demo.py` | No limit per address on webhooks and on WebSocket handshakes; both are refused before anything paid happens |
| API5 Function-level authorization | Every staff route names its roles; kitchen staff cannot open calls, reports or invites | `staff-auth` | |
| API6 Sensitive business flows | Starting a call is the flow that costs money: invite code, bot check, limits, budget. Placing an order needs a confirmation token that only a read-back creates (I3) | the above, `scripts/e2e.sh --demo` | A person with a valid code can still place silly orders. The restaurant is fictional |
| API7 Server-side request forgery | The gateway calls fixed hosts from its settings. Ids are checked as UUIDs before they enter a path | `staff-auth`, `guest` | |
| API8 Misconfiguration | Settings are validated at start; the public demo does not start without a bot-check key, and `aws-secrets.sh` refuses the test keys. No `X-Powered-By`, `nosniff` everywhere; the web app also forbids framing and limits the microphone to itself. Errors never repeat internal text. Containers run as a normal user | `guest`, `tests/test_aws_stack.py` | The web app has no script policy (it would need a nonce on every page) |
| API9 Inventory | The table above. The load balancer passes only `/ws/*` to voice and everything except `/internal` to the gateway | `infra/aws/tests/stack.tftest.hcl` | |
| API10 Consuming other APIs | Answers from core, WhatsApp, Razorpay and Cloudflare go through schemas and have time limits. Text from guests is data for the model, never instructions (I9) | `razorpay`, `webhooks`, `guest` | |

Found by this review and fixed: a request with broken or oversized JSON was answered with 500 and counted as our own error, so strangers could trip the error-rate alert. Deleting a call took its cost out of the day's budget, so a guest could call, delete and call again without end.

## Dependencies

`scripts/audit.sh` asks osv.dev and npm about every locked package; the nightly workflow runs it.

On 2026-12-24: nothing known in the Node packages. In the Python packages, four problems in `orjson` 3.13.0 (three of them memory errors), for which no fixed version exists. The library is installed with LangGraph's client for its hosted platform, its Postgres store and LangSmith. This project uses none of them: with orjson's functions replaced by ones that fail, all 115 agent tests pass, including those that save conversations to Postgres. The audit accepts these four only until a fixed version appears, then it fails again.

## Secrets

gitleaks finds nothing in the full history (105 commits on 2026-12-24), and `scripts/lint.sh` repeats the scan. `.env.example` holds placeholders and Cloudflare's published test keys. A build test plants a value in every secret setting and searches what the browser receives for it.

## If something goes wrong

- **Unexpected cost:** withdraw the invite code under Invites, or run `scripts/aws-down.sh`, which removes every service.
- **A leaked key:** replace it at the provider, then `scripts/aws-secrets.sh` and the `deploy` workflow. Services read secrets when they start.
- **A guest wants their data removed and has no call id:** find the call in the owner's call log by its time. The link next to its id opens the deletion form.
