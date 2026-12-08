Version: 2

# Consent to record order phrases for OrderBol speech tests

OrderBol is a portfolio project: a voice assistant that takes restaurant orders
in Hinglish for a fictional restaurant. To find out which speech-recognition
service understands Hinglish dish names best, we need recordings of real people
reading short, scripted order phrases (for example "do butter chicken aur ek
dal makhani").

What we record
- Your voice reading about 30 scripted phrases on this computer. No questions
  about you, no free speech.
- You get a code such as S01. Recordings, results and the code list use only
  that code. Your typed name is kept only in a consent record on this computer,
  never in the project's code repository.

How the recordings are used
- To test speech-recognition services. Your recordings are transcribed on this
  computer with open-source Whisper models, and sent over the internet to
  these companies to be transcribed under their API terms:
  - OpenAI (USA) and Sarvam AI (India).
  - ElevenLabs, with the account's "use data to improve models" setting
    switched off.
  - Deepgram (USA), with every request opted out of its model-improvement
    programme, so it does not keep the audio after replying.
  - Groq (USA), which does not keep the audio by default but may log a request
    for up to 30 days while investigating faults or abuse.
  Some of these companies process data outside India, mostly in the USA.
- Only for testing. We will not use your recordings to train or fine-tune a
  model; your code is put on a list so later training excludes it.
- Only summary numbers (such as error rates across all speakers) are published.
  The recordings themselves are never published or committed to the repository.

Keeping and deleting
- Recordings are kept on the project owner's computer until the project ends
  or you ask for deletion, whichever comes first.
- You can withdraw at any time, without giving a reason, by asking the project
  owner. Your recordings, consent record and every manifest row with your code
  are then deleted. Summary numbers computed earlier are recomputed without you.

Taking part is voluntary. You must be 18 or older.
