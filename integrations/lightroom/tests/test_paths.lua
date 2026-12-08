local H = require 'harness'
local Paths = require 'Paths'
local test, eq = H.test, H.eq

test('absolute paths in both styles', function()
  for _, path in ipairs({ '/Users/a/b.tif', 'C:\\Users\\a', 'C:/Users/a', '\\\\server\\share\\a' }) do
    eq(Paths.isAbsolute(path), true, path)
  end
  for _, path in ipairs({ 'a.tif', './a.tif', 'C:a.tif', '' }) do
    eq(Paths.isAbsolute(path), false, path)
  end
  eq(Paths.isAbsolute(nil), false)
end)

test('join keeps the style of the folder and does not double the separator', function()
  eq(Paths.join('/tmp/run/', 'a.tif'), '/tmp/run/a.tif')
  eq(Paths.join('C:\\Users\\me\\Temp', 'a.tif'), 'C:\\Users\\me\\Temp\\a.tif')
  eq(Paths.join('C:\\Temp\\', 'a.tif'), 'C:\\Temp\\a.tif')
end)

test('folder, leaf name and extension', function()
  eq(Paths.folderOf('/a/b/c.tif'), '/a/b')
  eq(Paths.folderOf('C:\\a\\b\\c.tif'), 'C:\\a\\b')
  eq(Paths.leafName('C:\\a\\b\\c.TIF'), 'c.TIF')
  eq(Paths.extension('/a/b/c.TIF'), 'tif')
  eq(Paths.extension('/a/b/noext'), '')
end)

test('paths preserve exact directory and file case on both Windows and macOS (only drive letter folds)', function()
  eq(Paths.same('C:\\Temp\\A.tif', 'c:/Temp/A.tif'), true)
  eq(Paths.same('C:\\Temp\\A.tif', 'C:\\temp\\A.tif'), false)
  eq(Paths.same('/tmp/A.tif', '/tmp/a.tif'), false)
  eq(Paths.same('/tmp//a.tif', '/tmp/a.tif'), true)
end)

test('the extended Windows form LocalSR may report is the plain path', function()
  eq(Paths.plain('\\\\?\\C:\\Photos\\a_upscaled_4x.png'), 'C:\\Photos\\a_upscaled_4x.png')
  eq(Paths.plain('\\\\?\\UNC\\server\\share\\a.png'), '\\\\server\\share\\a.png')
  eq(Paths.plain('/Users/me/a.png'), '/Users/me/a.png')
  eq(Paths.same('\\\\?\\C:\\Temp\\A.tif', 'c:/Temp/A.tif'), true)
end)

test('safe file names', function()
  eq(Paths.safeFileName('Holiday: 1/2.psd'), 'Holiday_ 1_2')
  eq(Paths.safeFileName('   ...  '), 'photo')
  eq(Paths.safeFileName(nil), 'photo')
  H.truthy(#Paths.safeFileName(string.rep('x', 500)) <= 120)
end)

test('macOS quoting keeps spaces, dollar signs, backticks and single quotes inert', function()
  eq(Paths.quote('/Users/me/My Photos/a.localsr-run', 'mac'), "'/Users/me/My Photos/a.localsr-run'")
  eq(Paths.quote("/Users/me/it's $HOME `x`/a", 'mac'), "'/Users/me/it'\\''s $HOME `x`/a'")
  eq(Paths.quote('/a/ü ö/a', 'mac'), "'/a/ü ö/a'")
end)

test('Windows quoting uses double quotes and refuses what cmd.exe would act on', function()
  eq(Paths.quote('C:\\Users\\me\\My Temp\\a.localsr-run', 'win'), '"C:\\Users\\me\\My Temp\\a.localsr-run"')
  eq(Paths.quote('C:\\a & b (1)\\x^y.localsr-run', 'win'), '"C:\\a & b (1)\\x^y.localsr-run"')
  local value, message = Paths.quote('C:\\100%\\a', 'win')
  eq(value, nil)
  H.truthy(message:find('percent'))
  eq((Paths.quote('C:\\a"b', 'win')), nil)
end)

test('quoting refuses empty paths and control characters on both platforms', function()
  for _, platform in ipairs({ 'mac', 'win' }) do
    eq((Paths.quote('', platform)), nil)
    eq((Paths.quote('/a\nb', platform)), nil)
    eq((Paths.quote('/a\0b', platform)), nil)
    eq((Paths.quote(nil, platform)), nil)
  end
end)

test('only the drive and UNC forms of the extended Windows prefix are converted', function()
  local volume = '\\\\?\\Volume{1234}\\a.png'
  eq(Paths.plain(volume), volume)
end)

test('names LocalSR refuses are refused here too', function()
  for _, path in ipairs({ '/p/AUX.tif', '/p/nul', 'C:\\x\\COM1.jpg', 'C:foo.tif', '/p/a.tif:x', '/p/b.tif.', '/p/c.tif ', '\\\\server\\share\\a.tif', '//server/share/a.tif' }) do
    H.truthy(Paths.requestPathProblem(path), path)
  end
  for _, path in ipairs({ '/Users/me/a.tif', 'C:\\Photos\\a b.tif', '/p/console.tif', '/p/COM10.tif' }) do
    eq(Paths.requestPathProblem(path), nil, path)
  end
end)

test('a generated name never is a reserved Windows device name', function()
  eq(Paths.safeFileName('AUX.psd'), 'AUX_')
  eq(Paths.safeFileName('com1'), 'com1_')
end)

test('Windows quoting rejects exclamation marks (cmd delayed expansion)', function()
  local quoted, message = Paths.quote('C:\\Photos!\\a.localsr-run', 'win')
  eq(quoted, nil)
  H.truthy(message:find('exclamation'))
end)

test('isDirectChild accepts only direct plain children inside the approved folder with exact case', function()
  eq(Paths.isDirectChild('/Users/me/out', '/Users/me/out/a.png'), true)
  eq(Paths.isDirectChild('/Users/me/out/', '/Users/me/out/a.png'), true)
  eq(Paths.isDirectChild('C:\\Photos', '\\\\?\\C:\\Photos\\a.png'), true)
  eq(Paths.isDirectChild('C:\\Photos', 'C:\\photos\\a.png'), false)
  eq(Paths.isDirectChild('/Users/me/out', '/Users/me/out/sub/a.png'), false)
  eq(Paths.isDirectChild('/Users/me/out', '/Users/me/out/../other/a.png'), false)
  eq(Paths.isDirectChild('/Users/me/out', '/Users/other/a.png'), false)
end)

test('Paths.same and isDirectChild accept macOS /var, /tmp, /etc and /private/... aliases', function()
  eq(Paths.same('/var/folders/ab/cd/T/LocalSR-1/results', '/private/var/folders/ab/cd/T/LocalSR-1/results'), true)
  eq(Paths.same('/tmp/LocalSR-1', '/private/tmp/LocalSR-1'), true)
  eq(Paths.same('/etc/hosts', '/private/etc/hosts'), true)
  eq(Paths.isDirectChild('/var/folders/ab/cd/T/LocalSR-1/results', '/private/var/folders/ab/cd/T/LocalSR-1/results/out.png'), true)
end)

test('requestPathProblem rejects dot and dot-dot traversal and outputFolderProblem rejects host-refused folders', function()
  for _, bad in ipairs({ '/Users/me/../etc/passwd', 'C:\\Photos\\..\\Windows\\a.tif', '/Users/me/./a.tif' }) do
    H.truthy(Paths.requestPathProblem(bad), bad)
  end
  for _, bad in ipairs({
    '/', 'C:\\', '/Users', '/Users/me', 'C:\\Users', 'C:\\Users\\me',
    '/Applications/out', '/System/out', 'C:\\Windows\\out', 'C:\\Program Files\\out',
    '/Users/me/.hidden/out', 'D:\\$Recycle.Bin\\out',
  }) do
    H.truthy(Paths.outputFolderProblem and Paths.outputFolderProblem(bad), bad)
  end
  for _, ok in ipairs({
    '/Users/me/Pictures/2026', '/tmp/LocalSR-1/results',
    '/var/folders/a/b/T/LocalSR-1/results', '/private/var/folders/a/b/T/LocalSR-1/results',
    'C:\\Users\\me\\AppData\\Local\\Temp\\LocalSR-1', 'D:\\Photos\\2026',
  }) do
    eq(Paths.outputFolderProblem and Paths.outputFolderProblem(ok), nil, ok)
  end
end)
