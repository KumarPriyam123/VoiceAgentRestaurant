# OrderBol: a voice agent that may take your order, but not guess it

*Text for a portfolio page. Figures in it must come from the README's generated tables.*

## The problem

At a busy restaurant in India, ordering is a conversation in two languages at once: "do butter naan, ek paneer tikka, aur teekha kam". Speech recognition trained on clean Hindi or clean English stumbles over exactly the words that matter, the names of the dishes. And a language model that is right most of the time is not good enough when a wrong total costs money and a wrong answer about nuts can hurt someone.

OrderBol takes such an order by voice, from a QR code on the table or from the web. It reads the order back, places it only after a yes, sends a confirmation with a payment link on WhatsApp, and shows it on a live kitchen screen. The restaurant is fictional and payments run in test mode.

## The idea

**The model talks. Code decides.** The language model turns speech into intentions such as "add two butter naan". Everything that must be right happens somewhere else:

- One service owns the menu, the carts and the orders. Prices, tax and totals are computed there, in whole paise. A model never supplies a number.
- An order needs a token that only a read-back creates. The token is signed and bound to the cart, its version and the total. Change anything and it is worthless.
- The step that places an order can be reached in one way: a clear yes, after a read-back that was heard to its end. No model holds a tool that could skip it.
- About allergies the agent states what the menu lists and calls a person. A filter catches sentences such as "it is safe for you" before they are spoken.

## How it is built

Six services: a Next.js page, an Express gateway for everything public, and four Python services for the restaurant's data, its tools (MCP), the conversation (LangGraph) and the voice. Postgres holds the data, Redis carries events to the kitchen screen, n8n sends messages and reports.

There are two voice pipelines behind the same page. The first chains voice activity detection, transcription, agent and speech synthesis, and every step can be measured and swapped. The second uses a realtime speech model over WebRTC. It is there for a more natural conversation, but it cannot be trusted with the read-back: what it says cannot be checked before the guest hears it. So the read-back comes from our own speech synthesis, and the realtime model stays silent until the guest's answer has been judged.

## Decisions I would defend

**Interrupting means forgetting.** When a guest talks over a reply, the agent's memory is cut to the words that were really played. Otherwise the agent believes the guest heard a price they never heard. If a read-back was cut short, a yes leads to another read-back and not to an order.

**The dish name is the metric.** General word error rate hides the errors that matter. The benchmark scores whether the right dish was understood, in ten configurations from four providers and two local models. It runs on synthetic audio so far and says so in every table.

**Fakes copy the real thing or they lie.** Twice, two services passed their own tests because both sides had made up the same wrong value. The guest page would never have shown "order placed". Now one test places a spoken order through all six real services, by protocol and from a real Chrome.

**Unknown cost counts as cost.** The public demo has a daily budget. A call that has not been priced yet counts at the most it can cost, and deleting a call does not give its money back to the budget. Both rules came from trying to get around the first version.

**Privacy as a feature that can fail.** The microphone opens only after the recording notice has played. Calls are deleted after 30 days or at once by the guest. The review before the demo found that the agent's own memory of conversations had been left out of the deletion. It is now covered, with a test.

## What went wrong

The repository keeps a log of every real problem with its cause and lesson. Two favourites:

- A security test that passed `/etc` as a path to code that deletes folders started a recursive delete on the root of my Windows drive. Windows refused the first folder and nothing was lost. The hole had been in the retention code for two weeks. Now only a call's own id can name a folder, and dangerous input never goes to code that acts on it.
- The checks said "no secrets found" while scanning zero commits. A check that looked at nothing has to fail.

## Where it stands

Built and tested: the ordering engine, both voice pipelines, WhatsApp and payment links, the kitchen screen, the automations, tracing and cost per call, the AWS stack and the limits for a public demo.

Not done yet: calls with real people through the paid models, recordings of real speakers for the benchmark, and the first deployment. The README marks what has been measured and what has not.

## What I took from it

- Put the promise in the structure. "Never order without a yes" is a missing edge in a graph, not a sentence in a prompt.
- Test the whole path early. Each service was right alone, and the system was wrong.
- Write down what was not verified. It is the most useful part of every hand-over.
