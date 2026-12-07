# Changelog (mobile app)

The desktop app has its own changelog in the repository root.

## [1.1.0] - Unreleased

- **New Photo XS, Photo S, Photo M, and Anime S models.** Replaces the v1 models with four bundled on-device PULSE models (~7.1 MB total), all running offline on the Neural Engine (iOS) or GPU/CPU via LiteRT (Android).
- **Automatic Photo M vs Photo S selection for Best.** On fast chips (A15 / High tier), Best automatically runs Photo M for higher detail; on slower chips (such as A13), Best uses Photo S so upscaling stays quick. Non-High devices can still opt into Photo M under Settings -> Upscaling -> Use Photo M for Best.
- **Anime mode.** Added Anime (Anime S) in the model menu for anime and cartoon artwork.
- **Device info in Settings.** Settings -> This Device shows the measured performance tier, the active model variant (Photo M, Photo S, Photo XS, or Anime S), compute unit, and tile speed.

## [1.0.1] - 2026-11-28

- **App Store listing only.** New name, subtitle and keywords so the app shows up for searches
  like "AI image upscaler", and a German store page ("Bilder hochskalieren"). The app is
  unchanged; this build exists because the App Store only takes new texts with a new version.

## [1.0.0] - 2026-11-22

- **LocalSR for iPhone.** Upscales photos 4x on the phone itself, on iOS 27 or later.
  Photos never leave the device, there is no account and the app has no network access.
- **LocalSR for Android phones.** The same app as a signed APK for Android 10 or later,
  outside the Play Store. Tablets get the phone layout and models for now.
- **Two bundled models.** Best and Fast, chosen per device, run on the Neural Engine with
  GPU or CPU as fallback.
- **Before and after.** Results open with a comparison slider and pinch to zoom, and save to
  Photos with add-only access.
- **Share extension.** Share a photo from Photos with "Upscale with LocalSR".
- **Full 4x.** An optional setting upscales 12 MP photos to 48 MP on phones with enough memory.
