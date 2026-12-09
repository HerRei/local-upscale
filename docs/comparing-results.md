# Comparing results

Every run of an image or video saves its own file. To compare finished results, open
**Outputs** in the left pane and tick two to four items. Results are grouped by
input, with its **Original** first. A picked row shows its slot number,
in the order picked. Choose **Compare these N** to open Compare. The
**Preview | Compare** tabs appear
while it is open; switching to Preview closes it and keeps the picks for the
session. Fewer than two picks closes Compare automatically. The first pick sets
the kind: choose all images or all videos. **Unpick all** resets that choice.

The list shows finished outputs, their model and, when recorded, quality,
scale and run time. A result whose file was moved or deleted is marked **File
missing** and cannot be newly selected. Failed, cancelled and interrupted runs
are not shown in Outputs. Removing an image from the queue or clearing the
queue removes its history, but leaves its result files in place; adding the
image again does not restore that history.

## Slider and boxes

With two versions of the same input, **Slider** puts slot 1 on the left and
slot 2 on the right. Drag the divider to compare them. Use the swap button
between the first two slots to exchange sides. With three or four picks,
**Boxes** shows every slot, normally in a two-column grid; on a very wide
canvas they can appear in one row. The layout switches to boxes when a third
item is added. For images, you can still select Slider to compare the first two,
and use a
slot's arrow to move slot 3 or 4 into slot 2. Items from different inputs can
be compared in boxes; the slider requires its first two slots to belong to the
same input.

In **Boxes**, the eye button on the original's slot hides the original, and the
results share its room; on a small window this makes each result larger. Two
landscape results stack when that shows them larger than side by side. While the
original is hidden, hold `M` to see it inside each result box at the same zoom
and position; let go to see the results again.

Below the comparison, each visible slot lists the available job details: models and
fixes in order, scale, output dimensions, time, requested device and completion date.
The device is the requested setting; the engine can use a different route. Older jobs
may have fewer details. Output dimensions appear when they can be read from the file.
The strip keeps one height, a title and four lines per slot: a line that does not fit is
cut, and **More** on the slot's title line (or hovering the slot) opens the full list.

Remove a pick with its **×** button or untick it in Outputs; **Clear** removes
the output history after confirmation; **Unpick all** removes all picks. Zoom
and pan are linked across boxes. Use the zoom controls or the mouse wheel, drag
to pan, and choose **Fit** to reset zoom. For images, at fit size Compare
uses previews; when zoom exceeds a preview's available detail, LocalSR loads
the visible region from the saved file at full resolution. Loading and file
errors are shown on the affected item. The swatch at the end of the zoom bar (or
**Settings > Appearance > Viewer background**) switches the background behind the
picture between checkerboard, black, neutral grey and white.

## Video playback

Two versions of the same video use the slider; three or four videos, or videos
from different inputs, use boxes. Each player has the same displayed rectangle,
with letterboxing when aspects differ, and zoom and pan stay linked.

One transport below the players controls every ready side: **Space** plays or
pauses, the timeline seeks by time, and the speed button cycles playback rates.
One side sounds: **Audio** offers each slot by its number and **Off**; slot 1 sounds
at first. The frame buttons beside Play, and Left/Right, step by one frame of the
highest frame rate among the picks (the divider keeps its arrow keys); every side
then shows the frame that holds that moment.
The timeline spans the longest video; shorter videos hold their last frame.
If a player buffers, every player waits and resumes together.

Formats that need a compatible playback copy use the same preparation as Preview.
Each side shows loading or an unavailable message independently. Conversion waits
until a running video job finishes, then retries. A compatible copy may be SDR and at
most 1280 pixels; source and saved output are unchanged. Closing Compare or
changing picks releases the players.

## Unfinished results

A job that was stopped with **Keep finished part** is listed like any other result and
marked **Unfinished**, with what it kept: `0:05 of 0:12` for a video, frames when that is
under a second, `12 of 40 tiles` for a photo.

An unfinished photo is a full-size picture: the finished tiles are enhanced and the rest
is left as in the original. A thin dashed line shows where the finished part ends. Point
at the Unfinished mark (the chip in Preview, the tag in a slot's details in Compare), or
focus it with the keyboard, to dim the rest and outline every finished tile; a click keeps
them shown.

With an unfinished video in Compare, playback and the timeline end where its kept part
ends, so every frame shown is compared with its own source frame. Under a second the
transport counts frames instead of time.

## Preview and result history

Preview continues to show the selected image and its current result, including
live tiles while it runs. **View > Previous Result** and **Next Result**
(Command-Option-Left and -Right on a Mac, Ctrl+Alt elsewhere) move through
available saved results in Preview. A new run returns Preview to the newest
result. **Open** and **Reveal** in the footer act on the result shown there.
Compare picks are independent of Preview's selected result.

## Try others…

For a single image in Upscale or Restore, **Try others…** under the model's
**Change…** opens the library with a checkbox per model. Pick **2 to 4
installed models**. Each one runs the whole image with the settings the plan
card shows, one after the other, as ordinary jobs behind any work already
queued, and saves its own file in the output folder with the model in the name
(`photo_upscaled_4x_swinir-m-real-x4-gan.png`, `photo_denoised_nafnet-sidd-width64.png`).
Each model gets at least the tile overlap it needs, as when you choose it in
the library.

A model that cannot keep the scale or the fix cannot be picked, and the
whole request is refused if one of them stops fitting before it is queued;
LocalSR does not change those settings to make a model fit. In Restore the
candidates are 1× models that fix the selected problem. The summary gives a
total time only when every model has been measured on this computer with the
same settings; otherwise it names the models that have not. Compare the saved
outputs, then use **Make my Best** or **Use for this job** in the library for
the one you prefer.

The queue row of the image reads like `Running SwinIR-M · 2 queued`.
**Cancel runs for this image** stops this image's running model and cancels its
queued ones; other images stay queued, and finished results stay. **Cancel
queue** (File > Cancel Queue, Command-.) still stops everything.

Finder actions and the command line still start one ordinary run.
