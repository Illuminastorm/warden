> **Archived.** This was the first idea (AI Robotics & Smart Devices track). The project switched to the AI Agents track — see `docs/FOCUS_AGENT_PLAN.md`. Kept for reference only; agents should not build from this file.

# Real-Life Sidekick — Hackathon Plan (Dec 2026)

Theme: **AI Robotics & Smart Devices — build something that senses and reacts.**
Constraints: solo, ~1 month, **$40 hardware budget** (assumed SGD; if it's USD you have extra headroom), household materials (cardboard, wire, tape, hot glue, old phone, chargers).

---

## 1. Ideas

| # | Idea | Senses | Reacts | Cost | Risk |
|---|------|--------|--------|------|------|
| A | **Desk Sidekick ("body" for your home agent)** — cardboard pan-tilt head with eyes, sits by your PC; you talk to it from your phone while outside, it watches the room and does things on the PC | camera, presence (PIR/ultrasonic), your voice | turns head, changes expression, speaks, runs tasks on your PC, messages you | ~$30 | Medium |
| B | **Cardboard rover with an old phone as its brain** — phone = camera + mic + speaker, ESP32 drives two motors; "go check if the door is closed", "find my bag" | phone camera, ultrasonic | drives, looks around, reports back | ~$25 | High (navigation is hard) |
| C | **Room / plant sentinel** — ESP32 + cheap sensors (soil, temp/humidity, light, motion); an agent decides when something's off and nudges you | environment sensors | phone notifications, LED/buzzer, servo-driven "flag" | ~$20 | Low, but less "robot" |
| D | **Focus buddy** — little cardboard creature that notices when you're on your phone / slouching / away too long and reacts with expressions and comments | camera, presence | face expressions, voice, head movement | ~$25 | Low–medium |

### Recommendation: **A**, with B as a stretch goal
- It merges with your existing idea (phone voice → home-PC agent), so the hard part you already wanted to build becomes the *brain*, and the hackathon gives it a *body*.
- It hits the theme directly: a clear **sense → think → react** loop that's easy to show on video.
- It works even if hardware is late: the brain plus a **simulated body** (web page face) is a valid entry on its own ("a simulation" is explicitly allowed).
- D's features (presence, expressions) fold into A for free; B can be bolted on later by putting the head on wheels.

---

## 2. System design (Idea A)

```
 [Phone]  --voice/text-->  Telegram bot or small web app (PWA)
    |                         reached via Tailscale (no open ports)
    v
 [Home PC "brain" — Python]
   - Speech-to-text  (faster-whisper / whisper.cpp, local)
   - Agent loop      (LLM with tool calls)
   - Vision          (OpenCV for fast face tracking; vision-LLM only on demand)
   - Text-to-speech  (Piper, local)
   - Tools: look(), turn_head(pan,tilt), set_face(mood), say(text),
            notify_phone(msg), run_task(...)  <- allowlisted only
    |
    |  WebSocket / MQTT over Wi-Fi
    v
 [ESP32 "body" — cardboard head]
   - 2 servos (pan/tilt), OLED or LED-ring eyes
   - PIR / ultrasonic presence sensor
   - camera (ESP32-CAM, or an old phone running an IP-camera app = free)
```

**Design rules**
- **Reflexes on the ESP32/OpenCV, thinking in the LLM.** Face tracking and "someone walked in" must be instant and free; the LLM only handles meaning ("what's on my desk?", "remind me…").
- **Keep model costs near zero:** local Whisper + Piper; a local model through Ollama if your GPU allows, otherwise a free/cheap API tier.
- **Safety:** an agent you can reach from outside that can act on your PC is a real attack surface. Tailscale only, allowlisted tools (no raw shell), confirmation on the phone for anything destructive, and a log of every action.

---

## 3. Budget (rough Shopee/AliExpress prices; check before ordering)

| Part | Qty | ~SGD | Notes |
|------|-----|------|-------|
| ESP32-CAM + USB programmer board | 1 | 10 | camera + Wi-Fi brain. Skip it and use a plain ESP32 (~7) if you use an old phone as the camera |
| SG90 micro servo (MG90S if you can stretch) | 2 | 4–6 | pan + tilt |
| 0.96" OLED (I2C) **or** WS2812 8-LED ring | 1 | 4 | eyes / mood |
| HC-SR501 PIR **or** HC-SR04 ultrasonic | 1 | 2 | presence / wake-up |
| Mini breadboard + jumper wires | 1 set | 4 | |
| 470–1000 µF capacitor + spare headers | — | 1 | stops servo brown-outs resetting the ESP32 |
| **Subtotal** | | **~27–31** | |
| *Buffer / stretch:* 2× TT gear motors + TB6612 driver | | 8 | only if you go for the rover |

**Free from home:** cardboard box (head + base), skewers/straws (linkages), bottle caps (wheels/knobs), rubber bands, hot glue, zip ties, tape, old USB charger (5V 2A) + cable, old phone (camera/screen), PC speaker/mic.

**Ordering tip:** order **on day 1**. Shopee local sellers arrive in days; AliExpress can take 1–2 weeks. Your plan in week 1 is software-only, so delivery time isn't wasted.

---

## 4. Month workflow (Dec 2 → ~Jan 1)

> Deadline assumed ~1 Jan; shift everything if yours is different. Week 4 overlaps Christmas, so it's deliberately light.

### Week 0 — Days 1–2 (Dec 2–3): Lock scope, order parts
- [ ] Write a one-paragraph pitch + **the demo you want to film** (work backwards from it).
- [ ] Define the MVP: *"I message it from outside → it looks around the room → tells me what it sees and reacts with a face."*
- [ ] Order parts (section 3).
- [ ] Set up a repo: `/brain` (Python), `/body` (ESP32 firmware), `/sim` (web face), `/docs` (log, diagrams).
- [ ] Install Tailscale on PC + phone; confirm you can reach the PC from mobile data.

### Week 1 (Dec 4–10): The brain, with a simulated body
Goal: the whole loop works end-to-end **with no hardware**.
- [ ] Phone link: Telegram bot (simplest) that receives voice notes/text.
- [ ] Speech-to-text (faster-whisper) and text-to-speech (Piper) working locally.
- [ ] Agent loop: LLM + tool calling. Tools are stubs that print or update the sim.
- [ ] `/sim`: a browser page with animated eyes plus two "servo" angles — the body's stand-in. The brain drives it over WebSocket **using exactly the protocol the ESP32 will use later**.
- [ ] Webcam (or phone IP-camera) → OpenCV face detection → `look()` returns "1 person, centre-left".
- **Milestone (Dec 10):** from your phone: "what's going on at home?" → sim face turns, looks, answers by voice/text.

### Week 2 (Dec 11–17): The body
Goal: cardboard head that moves and shows emotion, controlled by the brain.
- [ ] Flash the ESP32: Wi-Fi + WebSocket client, servo control, eyes (OLED/LED ring), presence sensor.
- [ ] Power properly: servos on 5V with the capacitor, shared ground. (Most "random reset" bugs come from here.)
- [ ] Cardboard head v1: box with the camera as the "nose", servo-in-base pan, second servo tilt. Prototype fast; it's allowed to be ugly.
- [ ] Swap the sim for the real body — same messages, so it should just work.
- **Milestone (Dec 17):** the head physically turns towards you and changes expression when you walk in.

### Week 3 (Dec 18–24): Sense → react, make it feel alive
Goal: it reacts on its own, not only when commanded.
- [ ] **Reflexes:** smooth face tracking (PID-ish servo easing), idle "breathing"/glances, blinks.
- [ ] **Events:** PIR triggers wake-up → greet → glance → sleep after X minutes.
- [ ] **Personality:** short system prompt plus a few moods mapped to faces; a short-term memory of today's events ("you left at 2pm").
- [ ] **Remote mode:** while you're out, it can send you a photo or summary on request or when something happens (motion while you're away).
- [ ] **Useful action on the PC:** 2–3 safe, allowlisted tasks (e.g. start a build or script you choose, read back a result, set a reminder).
- **Milestone (Dec 24):** full demo run, start to finish, without you touching the PC.

### Week 4 (Dec 25–29): Polish + buffer (Christmas week)
- [ ] Cardboard head v2: cleaner build, paint or markers, hide the wires. This matters more on video than you'd expect.
- [ ] Robustness: auto-reconnect Wi-Fi/WebSocket, timeouts, a fallback when the LLM is slow ("hmm, let me look…").
- [ ] Latency pass: measure voice → reaction time; cut wherever it's > 3 s.
- [ ] Stretch only if everything above is solid: put the head on a cardboard TT-motor base (Idea B).

### Final days (Dec 30 – Jan 1): Ship
- [ ] Film a **60–90 s demo video**: hook (it notices you walk in) → remote use from outside on your phone → useful action → close-up of the cardboard build.
- [ ] README: problem, architecture diagram, budget table (it shows off the $40 constraint), how to run it, safety notes.
- [ ] Submit early; don't spend the last night debugging.

---

## 5. Daily rhythm
1. **Start:** pick the *one* thing that should work by the end of the session.
2. **Build** in small steps; commit whenever something works.
3. **End:** record a 10-second clip of what works today plus 3 lines in `docs/log.md`. By the end of the month that's your demo footage and write-up, almost for free.
4. **Weekly:** on the milestone day, run the full demo. If a milestone slips by more than 2 days, cut scope (drop the rover first, then PC tasks), never the polish week.

---

## 6. Risks and fallbacks
| Risk | Fallback |
|------|----------|
| Parts arrive late | The sim body is a complete entry; keep it in the demo either way |
| ESP32-CAM is flaky / laggy | Use an old phone (IP-camera app) or the PC webcam as the eyes |
| Servos jitter or reset the board | Separate 5V supply, capacitor, shared ground, ease movements in software |
| LLM too slow / costly | Reflexes stay local; call the LLM only on request; use smaller models |
| Remote access is insecure | Tailscale only, no port forwarding, allowlisted tools, confirm on phone |

## 7. What judges will notice
- A **visible sense → react loop** within the first 10 seconds of the video.
- It's **useful**, not just cute (the remote "build things while outside" angle).
- **Resourcefulness:** cardboard + ~$30 + an old phone is a story in itself; show the budget table.
- It's **reliable live:** a short demo that always works beats a long one that sometimes does.
