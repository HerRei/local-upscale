# Suggestions: window copy and state looks

Replaces every entry of `PROVISIONAL` in `desktop/src/lib/autopilot.ts` and the provisional Labs
text in `SettingsSheet.svelte`. Design: `autopilot.md` 4.1, 4.3, 7.6. Strings are exact; `{…}` is
a value the window fills in. No string ends in a full stop unless it is a sentence.

Three changes to what the builder assumed, each explained where it appears:

- The middle level reads `Visible`, not `Clear` (section 4).
- Edit shows no line at all (section 2).
- After the check's download the photo is checked without a second click (section 6).

## 1. Labs switch

| Where | String |
| --- | --- |
| Label | `Suggestions` |
| Description (`setting-desc`) | `Checks a photo for noise and JPEG compression when you ask, and suggests one fix. Nothing changes until you press Use.` |

Off by default. "The check runs on this computer" is dropped: everything in LocalSR does.

## 2. `Not offered`

Sits in the `Found` row, as plain text in the value column, no button. The reason names the
thing in the way with the word the window uses for it, lower case after the colon unless it is a
label.

| Host code | When | `Found` shows |
| --- | --- | --- |
| `no_photo` | nothing open | no rows (as built) |
| `not_ready` | the photo is still being read | no rows; a line that flashes for a moment is noise |
| `several_photos` | 2 or more selected | `Not offered: {count} photos selected` |
| `video` | a video is selected | `Not offered: photos only` |
| `hdr` | HDR photo | `Not offered: HDR photo` |
| `too_small` | shorter side under 96 px | `Not offered: under {minimum} px` |
| `edit` | Task is Edit | no rows |
| `task` | any other task | `Not offered: only in Upscale & restore` |
| `not_photo` | Content is Illustration | `Not offered: Content is Illustration` |
| `quality` | Quality is custom (the panel says `Chosen by you`) | `Not offered: only at Quick or Best` |
| `size` | 3× or Custom | `Not offered: not measured at {scale}×` |
| `main_model`, own file | the upscaler is the user's file | `Not offered: not measured with your own file` |
| `main_model`, catalog | Kandinsky ImageSR | `Not offered: not measured with {upscaler name}` |
| `unavailable` | the engine lacks the check | `This engine cannot check photos. Update LocalSR.` |

- **Edit:** nothing is shown. Edit has no YOUR PHOTO section, the rows are already outside it
  in the code, and a line there would describe a feature that does not belong to the task. The
  Labs description says what Suggestions are for.
- `Not measured at 3×` becomes `not measured at 3×`, so `Not offered: Not …` does not read twice
  and all four "not measured" reasons look alike.
- The engine line drops the `Not offered:` prefix and uses the sentence the fix rows use
  (`This engine cannot stabilise. Update LocalSR.`, `FixList.svelte:344`).
- **`?` on every `Not offered` line** (one text, HelpTip label `Found`):
  `Suggestions were measured for one photo at a time, with Content on Photo, Quality on Quick or Best, at Same size, 2× and 4×, and with the upscaler the Quality picks.`

For the builder: Labs is hidden when the engine lacks the check, but a switch left on from
another engine still shows the engine line. Then the switch cannot be turned off. Show the Labs
section whenever `settings.suggestions` is on.

## 3. Checked, but no suggestion

`Found` shows the finding. `Suggested` shows one line, no button.

| Host code | When | `Suggested` shows |
| --- | --- | --- |
| `other_steps` | another fix, a step or Faces is ticked | `Not suggested: not measured with {row label}` (fallback `another step`) |
| `two_fixes` | two or more fixes ticked | `Not suggested: not measured with two fixes` |
| `upscaler_not_measured` | the upscaler is not the one the Quality picks | `Not suggested: not measured with {upscaler name}` |
| `size` | no measurement at this size | `Not suggested: not measured at {scale}×` |
| `busy` | a job runs or waits | `Available when the job finishes.` |

- `busy` uses the sentence the fix rows show while locked (`FixList.svelte:359`), without the
  prefix.
- These states add one sentence at the end of the `Found` `?` (section 4):
  `A suggestion is made with at most one fix ticked, no other step, and the upscaler {Quality} picks.`
  Not for `busy`.

## 4. Findings and the `?`

**Levels in `Found`:**

| Level | Noise | JPEG |
| --- | --- | --- |
| slight (only inside the `?`) | `slight noise` | `slight JPEG compression` |
| clear | `Visible noise` | `Visible JPEG compression` |
| strong | `Strong noise` | `Heavy JPEG compression` |

`Clear noise` reads as a command, like the `Clear` button under the file list, so the middle
level is `Visible`. Two findings are joined with ` · `, noise first:
`Strong noise · Visible JPEG compression`.

**`?` beside `Found`** (label `Found`): sentences in this order, each with its full stop, joined
by a space.

| Sentence | When |
| --- | --- |
| `ISO {iso} in the file.` | noise found and the file gives the ISO |
| `Noise in {n} of {m} places checked.` | noise found |
| `Blocks along the 8-pixel grid in {n} of {m} places checked.` | JPEG found |
| `{Other finding} was found too. One fix is suggested at a time, and {suggested row label} measured better.` | two findings, one suggested. E.g. `Visible JPEG compression was found too. One fix is suggested at a time, and Noise measured better.` |
| `Use ticks {row label} with {model} at {strength} strength. Nothing else changes.` | state `suggest`, row not ticked |
| `Use changes {row label} to {model} at {strength} strength. Nothing else changes.` | state `suggest`, row already ticked |
| `No time is shown because this model has not been timed on this computer.` | state `suggest`, no estimate |
| `A fix was not likely enough to help.` | `nothing_at_quality`, why `chance` |
| `A fix would add more time than {Quality} is meant to take.` | `nothing_at_quality`, why `time` |
| `No fix was measured for this finding.` | `nothing_at_quality`, why `not_measured` |

Without a count of places: `Noise in {n} places.` No plan sentence for `Already matches` and
`In use for this photo`: the row itself shows the model.

**`No confident finding`** gets a `?`:
`Checked {m} places for noise and JPEG compression. Blur, low light and other damage are not checked yet.`

## 5. The `Suggested` line

| Case | String |
| --- | --- |
| Row not ticked | `Tick {row label} · {model} · {strength}` |
| Row already ticked, other model or strength | `Change {row label} to {model} · {strength}` |
| Time known | `adds about 3 min` (as built) |
| Time known, no longer than now | `no extra time` |
| Time not known | nothing; the cost line is `{size} download` alone, or absent. The `?` says why (section 4). |

A second visible line saying that the time is unknown would be prose about nothing.

## 6. The check's model is missing

All in the `Found` row. The first click downloads, and the photo is then **checked without a
second click**: the button already says `Check this photo`, so that is what the click asked for.
If another photo is selected or a job has started by then, the row shows `Check this photo` and
waits for a click.

| State | Text | Link |
| --- | --- | --- |
| Missing | button `Check this photo · {size} download` | |
| Waiting in the download queue | `Waiting to download…` | `Cancel` |
| Downloading | `Downloading the check… {percent} %` | `Cancel` |
| Verifying | `Verifying…` | |
| Done | `Checking this photo…` | |
| Failed | `Could not download the check.` | `Try again` |
| Check asked while the model is missing (host refusal) | the Missing row again; the host sentence `Download the photo check's model first.` is not shown |

`Cancel` and `Try again` are `link-button`s. The failed line carries the download's own message
(`The model server did not deliver this model. Try again later.`) as its `title`.

## 7. Refused and failed

Use the pattern the panel already has for `Could not work out the plan.` `Try again`
(`EnhancePanel.svelte:1626`): plain text in the normal text colour, a `link-button` after it, the
technical message in `title`, `role="status"`. No red, no icon, no box, no modal.

| Case | Where | Text | Link |
| --- | --- | --- | --- |
| The check failed | `Found` value | `Could not check this photo.` | `Try again` |
| The engine cannot read it | `Found` value | `Not checked: {engine's reason, no full stop}` | |
| `Use` refused: photo or settings changed | one line under the `Suggested` block, empty key column, secondary colour | `Not used: the photo or the settings changed.` | |
| `Use` failed otherwise | same place | `Could not use the suggestion.` | `Try again` |
| `Undo` failed | same place | `Could not undo.` | `Try again` |

- The refusal moves from between `Found` and `Suggested` to under `Suggested`, next to the
  button that was pressed.
- It no longer says `Check again.` The row recomputes by itself when the settings change, and
  shows `Check this photo` by itself when the file changed, so the instruction asked for work
  that is not needed. This changes the host constant `CHANGED` (`autopilot.rs:68`) and the
  sentence in 4.3.
- The line goes when the plan changes (as built) or after the next click.

## Questions for the owner

1. **`Visible noise` instead of `Clear noise`?** Recommended: yes. `Clear` beside a noun reads as
   a button. The levels stay Slight, Clear, Strong in the code and in `autopilot.md`.
2. **Check without a second click after the 9 MB download?** Recommended: yes, for the photo the
   click was made on. It is the one place where a check starts without its own click.
3. **No line at all in Edit, and none for a missing time?** Recommended: yes to both. The
   alternative is `Not offered: only in Upscale & restore` above the Edit prompt and
   `time not measured` in the cost line.
