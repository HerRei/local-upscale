'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { isAbsolutePath, joinPath, safeFileName, toFileUrl, samePath } = require('../lib/paths');

test('absolute paths are recognised in both styles', () => {
  for (const path of ['/Users/a/b.tif', 'C:\\Users\\a\\b.tif', 'C:/Users/a', '\\\\server\\share\\a.tif']) {
    assert.equal(isAbsolutePath(path), true, path);
  }
  for (const path of ['a.tif', './a.tif', 'C:a.tif', '', null, undefined]) {
    assert.equal(isAbsolutePath(path), false, String(path));
  }
});

test('joinPath keeps the separator style of the folder and does not double it', () => {
  assert.equal(joinPath('/tmp/run/', 'a.tif'), '/tmp/run/a.tif');
  assert.equal(joinPath('C:\\Users\\me\\Temp\\run', 'a.tif'), 'C:\\Users\\me\\Temp\\run\\a.tif');
  assert.equal(joinPath('C:\\Temp\\', 'a.tif'), 'C:\\Temp\\a.tif');
});

test('safeFileName drops the extension and what a file system refuses', () => {
  assert.equal(safeFileName('Holiday: day 1/2.psd'), 'Holiday_ day 1_2');
  assert.equal(safeFileName('a<b>c|d?.tif'), 'a_b_c_d_');
  assert.equal(safeFileName('   ...  '), 'photo');
  assert.equal(safeFileName(undefined), 'photo');
  assert.equal(safeFileName('Untitled-1'), 'Untitled-1');
  assert.ok(safeFileName('x'.repeat(500)).length <= 120);
});

test('the extended Windows form LocalSR may report is converted at the boundary', () => {
  assert.equal(toFileUrl('\\\\?\\C:\\Users\\me\\a b.png'), 'file:/C:/Users/me/a%20b.png');
  assert.equal(toFileUrl('\\\\?\\UNC\\server\\share\\a.png'), toFileUrl('\\\\server\\share\\a.png'));
  assert.equal(samePath('\\\\?\\C:\\Temp\\A.tif', 'c:/Temp/A.tif'), true);
});

test('file URLs for both systems', () => {
  assert.equal(toFileUrl('/Users/me/My Photos/a b.tif'), 'file:/Users/me/My%20Photos/a%20b.tif');
  assert.equal(toFileUrl('C:\\Users\\me\\Temp\\a.tif'), 'file:/C:/Users/me/Temp/a.tif');
  assert.equal(toFileUrl('/tmp/ünï#1.tif'), 'file:/tmp/%C3%BCn%C3%AF%231.tif');
});

test('paths preserve exact directory and file case on both Windows and Unix (only drive letter folds)', () => {
  const { isDirectChild } = require('../lib/paths');
  assert.equal(samePath('C:\\Temp\\A.tif', 'c:/Temp/A.tif'), true);
  assert.equal(samePath('C:\\Temp\\A.tif', 'C:\\temp\\A.tif'), false);
  assert.equal(samePath('/tmp/A.tif', '/tmp/a.tif'), false);
  assert.equal(samePath('/tmp//a.tif', '/tmp/a.tif'), true);
  assert.equal(isDirectChild('C:\\Temp\\Out', '\\\\?\\C:\\Temp\\Out\\a.png'), true);
  assert.equal(isDirectChild('C:\\Temp\\Out', 'C:\\Temp\\out\\a.png'), false);
});

test('only the drive and UNC forms of the extended Windows prefix are converted', () => {
  const { plainPath } = require('../lib/paths');
  assert.equal(plainPath('\\\\?\\C:\\x\\a.png'), 'C:\\x\\a.png');
  assert.equal(plainPath('\\\\?\\UNC\\srv\\share\\a.png'), '\\\\srv\\share\\a.png');
  const volume = '\\\\?\\Volume{1234}\\a.png';
  assert.equal(plainPath(volume), volume);
});

test('names LocalSR refuses are refused here too, with a reason', () => {
  const { requestPathProblem } = require('../lib/paths');
  for (const path of ['/p/AUX.tif', '/p/nul', 'C:\\x\\COM1.jpg', 'C:foo.tif', '/p/a.tif:x', '/p/b.tif.', '/p/c.tif ', '\\\\server\\share\\a.tif', '//server/share/a.tif']) {
    assert.ok(requestPathProblem(path), path);
  }
  for (const path of ['/Users/me/a.tif', 'C:\\Photos\\a b.tif', '/p/console.tif', '/p/COM10.tif']) {
    assert.equal(requestPathProblem(path), null, path);
  }
});

test('a generated name never is a reserved Windows device name', () => {
  assert.equal(safeFileName('AUX.psd'), 'AUX_');
  assert.equal(safeFileName('com1'), 'com1_');
  assert.equal(safeFileName('Console'), 'Console');
});

test('samePath and isDirectChild accept macOS /var, /tmp, /etc aliases and Unicode NFC/NFD', () => {
  const { isDirectChild } = require('../lib/paths');
  assert.equal(samePath('/var/folders/ab/cd/T/localsr-1/results', '/private/var/folders/ab/cd/T/localsr-1/results'), true);
  assert.equal(samePath('/tmp/localsr-1', '/private/tmp/localsr-1'), true);
  assert.equal(samePath('/etc/hosts', '/private/etc/hosts'), true);
  assert.equal(
    isDirectChild('/var/folders/ab/cd/T/localsr-1/results', '/private/var/folders/ab/cd/T/localsr-1/results/out.png'),
    true,
  );
  assert.equal(samePath('/Users/me/Caf\u00e9/a.png', '/Users/me/Cafe\u0301/a.png'), true);
  assert.equal(isDirectChild('/Users/me/Cafe\u0301', '/Users/me/Caf\u00e9/a.png'), true);
});

test('requestPathProblem rejects dot and dot-dot traversal and outputFolderProblem rejects host-refused folders', () => {
  const { requestPathProblem, outputFolderProblem } = require('../lib/paths');
  for (const bad of ['/Users/me/../etc/passwd', 'C:\\Photos\\..\\Windows\\a.tif', '/Users/me/./a.tif']) {
    assert.ok(requestPathProblem(bad), bad);
  }
  assert.equal(typeof outputFolderProblem, 'function');
  for (const bad of [
    '/', 'C:\\', '/Users', '/Users/me', 'C:\\Users', 'C:\\Users\\me',
    '/Applications/out', '/System/out', 'C:\\Windows\\out', 'C:\\Program Files\\out',
    '/Users/me/.hidden/out', 'D:\\$Recycle.Bin\\out',
  ]) {
    assert.ok(outputFolderProblem(bad), bad);
  }
  for (const ok of [
    '/Users/me/Pictures/2026', '/tmp/run/results',
    '/var/folders/a/b/T/localsr-1/results', '/private/var/folders/a/b/T/localsr-1/results',
    'C:\\Users\\me\\AppData\\Local\\Temp\\localsr-1', 'D:\\Photos\\2026',
  ]) {
    assert.equal(outputFolderProblem(ok), null, ok);
  }
});
