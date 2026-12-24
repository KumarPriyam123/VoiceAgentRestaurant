# Demo video script

Three minutes: one order, from the guest's voice to the kitchen, and what it left behind. Speak normally; the pauses are part of the demo.

Until the video exists, the README shows a film of the same call made by `scripts/e2e.sh --browser --record docs/images/demo.gif`: real pages and services, with a scripted language model and tones instead of voices.

## Before recording

1. Real engines and models are set in `.env` (`docs/HANDOFF.md`, "Next"). Say in the video which ones are used.
2. WhatsApp test number, approved templates and Razorpay test keys work, and the phone in the shot is a registered recipient.
3. `scripts/dev.sh` shows every service healthy. On AWS: `scripts/aws-up.sh`, and an invite code made under Invites.
4. Screen: call page (`/call?table=4`) on the left, kitchen screen on the right, both at a size that can be read on a phone. The phone lies in view, notifications on for WhatsApp only.
5. One rehearsal call. Then delete it from the call page, so that the call log starts with the call in the video.
6. Hide bookmarks, other tabs and e-mail addresses. The number typed on the page is visible in the film: use the test recipient's and blur it afterwards.

## The three minutes

| Time | On screen | Say or do |
|---|---|---|
| 0:00 | Call page and kitchen screen | "This is a waiter you can talk to in Hinglish. The restaurant is fictional; the software is real. I'll order at table four." |
| 0:12 | Tick WhatsApp, type the number, Start call | Let the recording notice play to its end. "It says that it records, before the microphone opens." |
| 0:25 | Captions | **"Do butter naan aur ek paneer butter masala dena, teekha kam."** |
| 0:40 | Cart fills | Do not explain; the prices come from the database. |
| 0:45 | Reply is playing | Interrupt it: **"Ek naan aur."** The voice stops at once and the cart says three. |
| 1:00 | | **"Isme nuts hai kya? Mujhe allergy hai."** It says what the menu lists, promises nothing, and offers staff. |
| 1:20 | | **"Bas itna."** |
| 1:25 | Read-back with total | Let it finish. "Nothing is ordered yet. It needs a yes to exactly this." |
| 1:40 | | **"Haan."** The order appears on the kitchen screen in the same second. |
| 1:50 | Phone | WhatsApp confirmation and the test-mode payment link. Open the link, do not pay. |
| 2:05 | Kitchen screen | Accept, then Preparing. The status message arrives on the phone. |
| 2:20 | Owner's call log | Open the call: transcript, recording, seconds from end of speech to first sound, and what the call cost, line by line. |
| 2:40 | README, evaluation tables | "Every number here comes from a script and a versioned data set. This one is synthetic audio and says so." |
| 2:50 | Trace of the call | "One call, one trace, six services. The code and what broke along the way are in the repository." |

## Afterwards

- Read latency and cost from the call log and say nothing in the video that differs from them.
- If something fails on camera, keep it if the recovery is visible, otherwise repeat the whole call. Do not cut inside a turn: the pauses must be the real ones.
- Upload it, link it at the top of the README next to the film, and tick the box in `docs/phases/P14-demo-portfolio.md`.
- Delete the call on the privacy page if the voice in it is not yours.
