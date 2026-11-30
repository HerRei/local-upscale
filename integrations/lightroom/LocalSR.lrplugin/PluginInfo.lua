-- The plug-in's section of File > Plug-in Manager: where LocalSR is, and where results go.

local LrView = import 'LrView'
local LrPrefs = import 'LrPrefs'
local LrDialogs = import 'LrDialogs'
local bind = LrView.bind

local function sectionsForTopOfDialog(viewFactory, propertyTable)
  local prefs = LrPrefs.prefsForPlugin()
  propertyTable.appPath = prefs.appPath or ''
  propertyTable.resultsFolder = prefs.resultsFolder or ''
  propertyTable:addObserver('appPath', function(_, _, value) prefs.appPath = value end)
  propertyTable:addObserver('resultsFolder', function(_, _, value) prefs.resultsFolder = value end)

  return {
    {
      title = 'LocalSR',
      synopsis = bind { key = 'appPath', object = propertyTable },
      viewFactory:static_text {
        title = 'LocalSR does the work on this computer. Leave the location empty to let the system find it.',
        fill_horizontal = 1,
      },
      viewFactory:row {
        viewFactory:static_text { title = 'LocalSR location:', width = LrView.share 'localsr_label' },
        viewFactory:edit_field {
          value = bind { key = 'appPath', object = propertyTable },
          width_in_chars = 40,
          immediate = false,
        },
        viewFactory:push_button {
          title = 'Choose\226\128\166',
          action = function()
            local chosen = LrDialogs.runOpenPanel {
              title = 'Choose LocalSR',
              canChooseFiles = true,
              canChooseDirectories = true, -- LocalSR.app is a folder on a Mac
              allowsMultipleSelection = false,
            }
            if chosen and chosen[1] then
              propertyTable.appPath = chosen[1]
            end
          end,
        },
      },
      viewFactory:row {
        viewFactory:static_text { title = 'Results folder:', width = LrView.share 'localsr_label' },
        viewFactory:edit_field {
          value = bind { key = 'resultsFolder', object = propertyTable },
          width_in_chars = 40,
          immediate = false,
        },
        viewFactory:static_text { title = '(used when results are not saved beside the originals)' },
      },
    },
  }
end

return {
  sectionsForTopOfDialog = sectionsForTopOfDialog,
}
