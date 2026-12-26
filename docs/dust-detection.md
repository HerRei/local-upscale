# Finding dust and scratches by itself

Dust & scratches used to repair only what the person painted. A "find" request now looks for the
marks, keeps them apart from the person's strokes and lets the step fill the combination. The
detector is `src/localsr/core/dust_detect.py`: classical image processing, no model, nothing to
download, and no rights to clear. The mask files, the host commands and the protocol message are
described in `desktop/src-tauri/src/found_marks.rs` and `protocol/README.md` (`dust_find_request`).

## What the person gets

- `find_marks(media_id, sensitivity)` returns the number of marks and their boxes. The marks are
  kept per photo, separate from the strokes (`repair_found` on the media item).
- The mask the step fills is the found marks with the person's strokes drawn over them in order:
  a paint stroke adds, an erase stroke removes (also found pixels). Searching again replaces the
  found marks and keeps every stroke; `clear_found_marks` takes them off and keeps the strokes.
- Sensitivity runs from 0 (few, sure marks) to 1 (many, some doubtful). The stops are 0.15
  (Careful), 0.35 (the default) and 0.6 (Thorough).

## How it works

1. The luminance is compared with its 7 x 7 median (a mark narrower than about 3 px leaves a
   residual), also at half and quarter size for wider marks.
2. The residual is divided by its local scatter (31 x 31 clipped mean), so grain and detail raise
   the bar. Regions above 2.5 times the scatter, of one sign, are candidates.
3. A candidate is kept when it is a speck (up to 300 px, 40 px long) or a thin line (12 px or
   longer, up to 4.5 px wide: hairs, fibres and scratches in any direction) and passes five limits
   that move with the sensitivity: seed strength in scatters, peak in grey levels, peak relative to
   the local brightness, local texture compared with the picture's calm areas, and how many other
   candidates lie within about 70 px (dust is rare around a mark; foliage, fabric, rough water and
   skin pores are not).
4. Regions next to a strong edge of the picture itself (a wider 15 px median changing by 4 grey
   levels per pixel or more within 4 px) are skipped when they lie mostly there: window frames and
   outlines produce thin residuals that look like scratches.
5. The kept regions grow by 1 px and are split into marks (specks or lines) for the list.

The picture is processed in bands of 1536 rows with 160 rows shared, so a 24 megapixel scan needs
about 1.1 GB of working memory (measured on ddp's CPU, 24 threads) and takes seconds. The noise
level and the calm areas (steps 2 and 3) are read once from strips spread over the whole picture
and used by every band, so the result does not depend on where the bands end: before, a band that
was all texture took itself for calm (a test picture with a clean half and a heavily textured
half marked 16 specks in the textured half when cut into bands and none when not). The half and
quarter size pictures are padded to a multiple of 2 or 4 first, so their marks line up with the
picture to the last column.

## How the numbers were measured

The generator, the scorer and the sheet maker are kept with the 0.7.0 lane notes, outside this
repository. The generator composites realistic
specks, hairs, fibres and scratches (both light and dark, partial opacity, soft edges) on ten CC0
photos, 3000 x 2000 crops at native size: foliage, beech forest, fabric, a portrait with hair,
night sky with stars, a real T-Max 100 grain scan, beach, a blonde portrait, a building facade and
waves. Marks have known masks. A mark counts as found when half of its pixels are marked; a
marked region is true when 40 % of it lies within 2 px of a real mark. "Visible" marks are those
that change the picture by at least 25 grey levels on average. False marks are counted on the
same photos without marks, per megapixel.

| Method | visible marks found (smooth photos / all ten) | false marks per MP (smooth / fine texture / stars) | precision |
|---|---|---|---|
| Black/white top-hat, 18 levels | 0.35 (all) | 2765 / 803 / 487 | 0.02 |
| Black/white top-hat, 30 levels | 0.49 (all) | 3098 / 1676 / 10631 | 0.02 |
| 7 x 7 median residual, size filter only | 0.74 (all) | 420 / 246 / 145 | 0.12 |
| Careful, 0.15 | 0.42 / 0.31 | 5.6 / 0.7 / 51 | 0.73 |
| Default, 0.35 | 0.54 / 0.40 | 15.6 / 2.1 / 56 | 0.65 |
| Thorough, 0.6 | 0.64 / 0.48 | 40 / 8.1 / 66 | 0.51 |
| Maximum, 1.0 | 0.70 / 0.56 | 142 / 52 / 105 | 0.28 |

"Smooth" is the six photos that are neither fine texture (foliage, beech forest, fabric) nor stars.
The synthetic marks are heavy (about 70 specks per MP), so numbers describe a very dusty scan.
The default balances found marks against false marks that would be filled; the stops are placed
where the false-mark rate on smooth photos roughly doubles.

Per photo at the default (visible marks found / false marks per MP): blonde portrait 0.77 / 2.7,
grain scan 0.76 / 10.3, portrait with hair 0.60 / 7.2, waves 0.54 / 3.3, stars 0.45 / 56, beach
0.31 / 60 (sand and foam are texture too), foliage 0.29 / 3.0, facade 0.26 / 10.3, beech forest
0.04 / 3.2, fabric 0.00 / 0.

## Many marks

The answer also says how many marks there are per megapixel and whether that is "many" (above 50 per
megapixel, from 20 marks on). Stars, glints, sand and small text are marked like dust, so a high
rate is the sign to look at the marks before the step fills them. Measured at the default (0.35),
marks per megapixel on the ten clean photos (3000 x 2000 crops): 0.0 to 11.8 for eight of them,
24.8 for the night sky photo and 55 for the beach (sand and foam); on 13 real scans 1.7 to 69 (the
two dustiest ones, 59 and 69). On a synthetic night sky with 400 stars on 6 megapixels: 66.5 at
every stop; 10 glints on dark metal: 10 per megapixel at every stop (the rate cannot tell those
from dust, but a handful of marks is not "many"); a page of 12 px text: 2.7 at the default and 31
at 0.6. At 0.15 the same photos and scans give 0.0 to 28.5, at 0.6 0.0 to 154. The limit sits above all
clean photos but the beach, and flags the sky with stars and the two very dusty scans, where
looking at the marks first is right too. Nothing else changes: the default sensitivity stays 0.35.

## What it cannot do

- On fine texture (foliage, fabric, rough water) a mark is as strong as the picture's own detail, so
  few are found, and nothing is guessed there. The default finds about a tenth of the visible marks
  on the three texture photos (foliage 0.29, beech forest 0.04, fabric 0.00).
- A star is a light speck like dust: on a night sky about 56 false marks per megapixel remain at the
  default (Careful 51). Paint over such photos by hand, or search and then clear.
- Faint marks (under about 25 grey levels) are mostly missed; broader marks (over about 20 px) are
  left to the person.
- Details that look like marks are marked at the higher stops: eye highlights, teeth, thin branches,
  window glints. Real scans (public-domain negatives from the Nationaal Archief and the Library of
  Congress; sheets of 12 scans were checked by eye) show the same.
- A learned detector would see shape and context; the plan for training LocalSR's own small model
  on CC0 pictures with the same generator is written down in the lane notes. The published options have no
  clear rights (Bringing Old Photos Back to Life: MIT code and weights per its README, but the
  scratch detector's training data is unreleased and the mirrors call the weights research-only).

## Painting marks and objects

These details came from [Known limitations](../KNOWN_LIMITATIONS.md).

- **Dust & scratches** repairs only the places you paint or it finds. Painted marks up to about
  8 px wide are filled from the pixels right beside them (OpenCV's Telea method). Wider marks are
  filled by MI-GAN, a 28 MB model downloaded with the first start that has paint: it continues the
  surroundings into the gap, taking about a quarter of a second on the CPU for each group of
  nearby marks, so a photo with many large marks takes some seconds longer. What counts is the
  painted width: a hairline painted with a wide brush is filled as a wide mark (in tests MI-GAN did
  better than Telea there too). A mark across a face, lettering or other fine detail can still come
  out wrong, and a large mark on a perfectly smooth gradient can show faint texture. Marks are
  strokes, so a scratch painted in four strokes counts as four marks. The window and the host draw
  the paint separately and can differ by a pixel at a stroke's edge; the result follows the host.
  On a trackpad, move the picture with Space held or the zoom controls while painting. Videos
  cannot be repaired.
- **Remove objects** fills the places you paint over an object, each object in a window about
  twice its size around it. Classic (no model) copies patches from that window at full resolution:
  it is good for thin things (cables, posts, small signs, specks on plain ground, objects up to
  about 48 px thick) and poor for large objects, where it can copy another object of the photo
  into the gap or leave a flat patch. GAN uses MI-GAN at 512 px: plausible ground and walls, soft
  and sometimes smeared for objects larger than a few hundred pixels, because the window is reduced
  to 512 px and enlarged again. Automatic picks Classic for thin objects and the learned fill for
  thicker ones. There is no generative fill model in the catalog: tried on photos with 512 to
  768 px windows, FLUX.2 klein (4 steps) painted a new scene into the hole instead of removing the
  object, and Flex.2 preview (20 steps) painted a new object in most cases, at 15 to 75 minutes and
  8 GiB per window on a CPU. Neither beat Classic and GAN, which at least invent nothing. Videos are
  not supported.
- Loading the photo for `find_marks` peaks at about 2.2 GB at 24 MP and 3.5 GB at 50 MP. At the
  default it finds about half of the marks that change the picture by 25 grey levels or more on
  smooth areas and marks about 16 other places per megapixel (`Many marks. Check them first.` warns
  above 50 marks per megapixel from 20 marks on).

## Changing it

Score the same ten photos with the same marks before and after any change, and keep the stops where
the false-mark rate on smooth photos stays about as above.
