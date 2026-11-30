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
  assert.equal(samePath('\\\\?\\C:\\Temp\\A.tif', 'c:/temp/a.tif'), true);
});

test('file URLs for both systems', () => {
  assert.equal(toFileUrl('/Users/me/My Photos/a b.tif'), 'file:/Users/me/My%20Photos/a%20b.tif');
  assert.equal(toFileUrl('C:\\Users\\me\\Temp\\a.tif'), 'file:/C:/Users/me/Temp/a.tif');
  assert.equal(toFileUrl('/tmp/ünï#1.tif'), 'file:/tmp/%C3%BCn%C3%AF%231.tif');
});

test('paths compare case-insensitively only on Windows paths', () => {
  assert.equal(samePath('C:\\Temp\\A.tif', 'c:/temp/a.tif'), true);
  assert.equal(samePath('/tmp/A.tif', '/tmp/a.tif'), false);
  assert.equal(samePath('/tmp//a.tif', '/tmp/a.tif'), true);
});
