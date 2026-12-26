# Image metadata and color behavior

LocalSR applies EXIF orientation to pixels exactly once before inference and writes orientation `1`
to outputs. It regenerates EXIF pixel width/height from the encoded output. To reduce accidental
privacy leakage, metadata preservation is intentionally an allow-list: DateTime (`306`), Artist
(`315`), and Copyright (`33432`). GPS, camera/body serials, host/device names, software history,
maker notes, and embedded thumbnails are not copied.

When a readable source ICC profile is present, pixels are converted to sRGB and the resulting sRGB
profile is embedded in JPEG, PNG, TIFF, WebP, and (on macOS) HEIC outputs when that encoder supports it. DNG pixels
are developed through LibRaw into sRGB; LocalSR does not claim to preserve the original RAW camera
profile or full DNG metadata, except in a DNG output (see below). Invalid ICC data produces a warning rather than being copied.
Grey and CMYK profiles convert to sRGB the same way. 16-bit grey PNG and TIFF files are scaled
to 8 bits, the precision LocalSR works in. A 32-bit floating-point grey TIFF whose values run
from 0 to 1 is scaled the same way; floating-point images with larger values, and floating-point
colour TIFFs, are refused with a message.

A grey source (a grey, black-and-white or grey-palette file, or an RGB file whose channels are
all equal) has no colour, so LocalSR saves only the luma of the model's result: models trained
on colour images otherwise tint grey manga pages and scans. The file stays RGB. RGB images with
unequal channels, including some compressed grey JPEGs, are treated as colour. The live preview
shows the model output before this save-time adjustment.
Other camera RAW formats are developed the same way. Pillow reads the TIFF structure of some of
them only (NEF, CR2), so LibRaw supplies the date and the author of all of them, and the JPEG
preview inside the file the copyright: a CR3, ARW, RAF, ORF or RW2 keeps DateTime, Artist and
Copyright like a DNG does. HEIC/HEIF and JPEG XL are decoded by macOS, which applies the orientation and
keeps the colour profile and the allow-listed tags. GIF, HEIC and other multi-image files use
their first image; the job's notes say so for an animated or multi-page file. A JPEG holds at
most 64 KB of EXIF: a copied tag too long for that is left out and the job's notes say so.

PNG, TIFF, WebP, and HEIC preserve and resize an input alpha channel. JPEG cannot carry alpha and is
written as RGB. EXIF fields unsupported by an output encoder are not claimed as preserved. Turning
metadata preservation off omits both the safe EXIF subset and ICC profile.

HEIC output exists on macOS only. LocalSR writes a lossless TIFF carrying the sRGB profile, the safe
EXIF subset and any alpha, and `/usr/bin/sips` (ImageIO) encodes it at the chosen quality (the same
slider as JPEG), so metadata is kept as for the other formats. HEIC stores 8-bit colour here.

Every final image is encoded to a LocalSR-owned temporary sibling and is given its final name only
after encoding succeeds. That step never replaces a file: if one appeared at the name while the job
ran, the job fails for that item and the existing file is untouched.

## DNG output

A camera RAW photo can be saved as a Linear DNG (`output_format = "dng"`, always 16-bit), so a RAW
editor (Lightroom, Capture One, darktable, RawTherapee) keeps editing the result as a RAW file. The
DNG holds the result as demosaiced linear values in the camera's own colours (PhotometricInterpretation
LinearRaw), with the camera's colour matrix, the as-shot white balance (AsShotNeutral), a
BaselineExposure that restores the brightness LocalSR gave the picture, and DefaultCrop, in a
Digital Negative 1.4 file with an 8-bit preview. The metadata it carries follows the same allow-list
as every other format plus what a RAW editor needs: the camera make and model (always, they name
the colour profile), and, when metadata preservation is on, DateTime, Artist, Copyright, the lens
model, ISO, exposure time, aperture and focal length. GPS, serial numbers and maker notes are not
copied, as everywhere else. With metadata preservation off, the file carries the camera make and
model only. The Exif tags hold 7-bit ASCII, so Artist, Copyright and the lens name get a plain form
there (a copyright sign becomes "(c)", accents are dropped, characters with no ASCII form become
"?"), and the whole text goes into the file's XMP packet (dc:creator, dc:rights, aux:Lens), where
RAW editors read it first. A date that is not a real EXIF date and time ("2026-05-01") is left out.
A photo that is not a camera RAW cannot be saved as a DNG: the app saves it as a 16-bit
TIFF instead, and the engine refuses the combination.

What a DNG keeps (from [Known limitations](../KNOWN_LIMITATIONS.md)): the picture developed from
the RAW file, carried back into the camera's colours. A RAW editor can change exposure, white
balance and tone freely, but the highlights LibRaw clipped when it brightened the picture (about
1 % of the pixels) and colours outside sRGB are gone, and the noise reduction and sharpening are
baked in. The file is uncompressed (about 6 bytes per pixel) and limited to 4 GB, so a photo
larger than about 700 megapixels at its output size cannot be saved as a DNG. A DNG made from a
DNG source, or from a camera LibRaw has no colour matrix for, carries no camera profile of its
own: the colours are right, but the editor shows its white balance as 6500 K. The camera maker's
default crop is carried as the DNG's crop for the cameras LibRaw knows it for (Sony, Fujifilm and
others), not for photos that came as DNG or that LibRaw turns. Compare shows a DNG result up to
179 megapixels at full size and says so above that (the preview still works). The file is checked
with exiftool, LibRaw and Apple's RAW engine.

HEIC/HEIF and JPEG XL photos open on macOS only, where the system decodes them; Windows and Linux
would need an HEVC decoder LocalSR does not ship. Animated GIFs and HEIC bursts use their first
image.
See `docs/architecture/image_bit_depth.md` for how the colours are recovered.

This product includes DNG technology under license by Adobe.
