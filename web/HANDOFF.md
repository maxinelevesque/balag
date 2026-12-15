# Game host handoff

Use the public [balag repository](https://github.com/maxinelevesque/balag)
at branch `web/voice-response` while the PR stack is under review. Record
`git rev-parse HEAD` with feedback. No private history or game code is needed.

If you received the prebuilt ZIP, unpack it on your HTTPS host and open
`soak.html`. The revision is in `REVISION.txt`. Skip the build and copy steps.
Run the audition in the foreground for ten minutes, starting at low volume.
The section counter records transport callbacks. Listen for audible changes
and dropouts as well.

1. From `web/`, run `npm ci --ignore-scripts && npm test` with Node 22+.
   Copy the complete `dist/` directory as static files. The top-level module
   loads a sibling worklet by URL. Preserve the file names and serve JavaScript
   MIME types over HTTPS. Allow same-origin AudioWorklet modules in CSP.
2. Copy [the test cue](golden/spatial-nrt-study/source.json) as `cue.json`.
   This ten-bar fixture needs no sample downloads. For the device audition,
   copy `soak.html`, `soak.mjs` and the original `golden/spatial-nrt-study/source.json`
   path next to `dist/`. Open the page in Safari and tap Start audition.
3. Try the following in a user gesture handler. Use one context across cues.
   For game music, export with `balag --project song export web --json` and
   keep transition rules in the host. Pass a resolver as the second load
   argument when assets live elsewhere. Stop performances before disposing
   their emitters. The game owns closing the context.

```js
const context = new AudioContext()
await context.resume()
const { BalagWeb } = await import('./dist/index.js')
const engine = await BalagWeb.create({context, quality: 'auto'})
const bundle = await (await fetch('./cue.json')).json()
bundle.sections = [
  {id:'explore', name:'Explore', bars:[1,5]},
  {id:'combat', name:'Combat', bars:[6,10]},
]
const cue = await engine.load(bundle)
if (cue.capabilities.length) throw Error(JSON.stringify(cue.capabilities))
const perf = cue.play({loop:{section:'explore'}, gainDb:-12})
const lead = engine.spatial.emitter({position:[1,0,-2]})
perf.routeTrack('lead', lead)
perf.setMacro('brightness', .8, {rampBeats:2})
perf.queueSection('combat', {at:'nextBar', crossfadeBeats:1})
```

The fixture should have no capability findings. Expect an audible cue,
a lead to the right and a transition at the next bar. Try the same calls
against the interim performer and compare the signatures in
[contracts.ts](src/contracts.ts). Report the first disagreement, including
the field path, expected value and actual value. For audio, include the
device model, OS and browser version, output route, sample rate, context
state changes, final counter text, affected bar or elapsed time, and what
you heard. A ten-minute run is a device observation. Timer gaps are
diagnostics and do not count as measured audio underruns.
