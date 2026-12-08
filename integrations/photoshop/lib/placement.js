'use strict';

/** The percentage that makes an image of `image` size fit inside a canvas of `canvas` size. */
function fitPercent(canvas, image) {
  if (!(canvas.width > 0 && canvas.height > 0 && image.width > 0 && image.height > 0)) return 100;
  return Math.min(canvas.width / image.width, canvas.height / image.height) * 100;
}

/** The batchPlay descriptor that places a file as a smart object at its own size. */
function placeDescriptor(token) {
  return {
    _obj: 'placeEvent',
    null: { _path: token, _kind: 'local' },
    freeTransformCenterState: { _enum: 'quadCenterState', _value: 'QCSAverage' },
    offset: {
      _obj: 'offset',
      horizontal: { _unit: 'pixelsUnit', _value: 0 },
      vertical: { _unit: 'pixelsUnit', _value: 0 },
    },
  };
}

module.exports = { fitPercent, placeDescriptor };
