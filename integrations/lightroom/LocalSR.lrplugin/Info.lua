-- LocalSR for Lightroom Classic. Lightroom reads this file to learn what the plug-in offers.
-- The plug-in is plain Lua; the work itself is done by the LocalSR desktop app, which has to
-- be installed (docs/adobe-plugins.md).

return {
  LrSdkVersion = 6.0,
  LrSdkMinimumVersion = 6.0,

  LrToolkitIdentifier = 'com.localsr.lightroom',
  LrPluginName = 'LocalSR',
  LrPluginInfoUrl = 'https://localsr.com',

  -- The settings shown in File > Plug-in Manager.
  LrPluginInfoProvider = 'PluginInfo.lua',

  -- Library > Plug-in Extras and File > Plug-in Extras.
  LrLibraryMenuItems = {
    {
      title = 'Edit in LocalSR\226\128\166',
      file = 'RunLocalSR.lua',
      enabledWhen = 'photosSelected',
    },
  },
  LrExportMenuItems = {
    {
      title = 'Edit in LocalSR\226\128\166',
      file = 'RunLocalSR.lua',
      enabledWhen = 'photosSelected',
    },
  },

  VERSION = { major = 0, minor = 1, revision = 0, build = 1 },
}
