# Result names and Save as

## Names

Results are saved in the **Save to** folder. With **Automatic**, LocalSR names them as it always
has: `photo_upscaled_4x.png`, and for an edit `photo_localsr_edit_1a2b3c4d.png`, where the end is
the job's id.

**Change…** next to **Name**, in the **Output** sheet or in Edit's **Advanced** section, sets a
pattern of your own. Both places show the same pattern. It is built from parts and your own text:

| Part | Becomes |
| --- | --- |
| `{name}` | the photo's name |
| `{task}` | what was done, like `upscaled` or `edit` |
| `{scale}` | the scale or size, like `4x` |
| `{model}` | the model, shortened to at most 24 characters |
| `{date}` | the day the job was started, like `2026-12-08` |
| `{seed}` | the Edit seed |

A part button adds its part with a `_` where needed, and the line under the field shows the name
the next result will get. A part that is empty for a job (the seed of an upscale) is left out
together with one separator next to it. A pattern the host cannot use, for example one that would
make a name Windows cannot open, is refused with the reason and not saved. **Automatic** goes back
to the automatic names.

Existing files are never replaced: when a name is taken, the new result gets `_1`, `_2` and so on.
When a name would be too long for the system, `{name}` is shortened first.

## Save as

**Save as…** in the status bar, **File → Save Result As…**, or `Cmd+Shift+S` (macOS) /
`Ctrl+Shift+S` (Windows, Linux) saves a copy of the result on screen under another name or in
another folder. The system's own save panel opens with the result's name filled in, so it asks
before replacing a file. The result in the **Save to** folder stays where it is; a line in the
status bar names the copy and **Show** opens its folder.

On macOS and Windows the panel opens in the folder you used last. On Linux it opens in the
folder of the last copy, or in the result's own folder before the first one.

Save as works for image and video results. An image sequence (a `.frames` folder) has no Save as;
use **Show** and copy the folder.
