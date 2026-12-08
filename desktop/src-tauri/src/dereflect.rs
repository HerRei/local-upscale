//! The tiles Reflections works in, for the time a job is counted in. The rule is the engine's
//! (`tile_grid` in src/localsr/core/dereflect.py, the authors' `TilingDataset`): square tiles of
//! the photo's short edge and at least 768 px, at most four per axis with 64 px or more of
//! overlap, on the photo enlarged so its short edge is 768 px when it is smaller. The engine
//! writes tests/fixtures/dereflect_grid.json from its function and this mirror is tested
//! against that file.

/// The side the model sees every tile at.
pub const PROCESSING_RESOLUTION: u32 = 768;
const MAX_TILES_PER_AXIS: u32 = 4;
const MIN_OVERLAP: u32 = 64;
/// Cap on the long edge when enlarging a narrow strip/banner to `PROCESSING_RESOLUTION`
/// (`MAX_UPSCALED_LONG_EDGE` in the engine).
const MAX_UPSCALED_LONG_EDGE: u32 = 8192;
/// The authors' default, tiles of the short edge (`SHORT_EDGE_TILES` in the engine).
pub const SHORT_EDGE_TILES: bool = true;

/// Square tiles of `side` px over the `width` x `height` picture the step works on, as
/// (x0, y0, x1, y1).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DereflectGrid {
    pub width: u32,
    pub height: u32,
    pub side: u32,
    pub tiles: Vec<(u32, u32, u32, u32)>,
}

fn required_side(size: u32) -> u32 {
    (size + (MAX_TILES_PER_AXIS - 1) * MIN_OVERLAP).div_ceil(MAX_TILES_PER_AXIS)
}

fn starts(size: u32, side: u32) -> Vec<u32> {
    if size <= side {
        return vec![0];
    }
    let mut starts: Vec<u32> = (0..=size - side)
        .step_by((side - MIN_OVERLAP).max(1) as usize)
        .collect();
    if starts.last() != Some(&(size - side)) {
        starts.push(size - side);
    }
    starts
}

/// The tiles of a `width` x `height` photo, `None` for a photo without pixels.
pub fn dereflect_grid_with(width: u32, height: u32, short_edge: bool) -> Option<DereflectGrid> {
    if width == 0 || height == 0 {
        return None;
    }
    let target = if short_edge {
        width.min(height).max(PROCESSING_RESOLUTION)
    } else {
        PROCESSING_RESOLUTION
    };
    let (mut width, mut height) = (width, height);
    if width < target || height < target {
        // Python's round(), half to even, as the engine computes it.
        let scale = f64::from(target) / f64::from(width.min(height));
        let cap = f64::from(MAX_UPSCALED_LONG_EDGE);
        width = (scale * f64::from(width)).round_ties_even().min(cap) as u32;
        height = (scale * f64::from(height)).round_ties_even().min(cap) as u32;
    }
    let low = required_side(width)
        .max(required_side(height))
        .max(MIN_OVERLAP + 1);
    let high = width.min(height);
    let side = if low > high {
        high
    } else {
        low.max(target.min(high))
    };
    let tiles = starts(height, side)
        .into_iter()
        .flat_map(|y| {
            starts(width, side)
                .into_iter()
                .map(move |x| (x, y, x + side, y + side))
        })
        .collect();
    Some(DereflectGrid {
        width,
        height,
        side,
        tiles,
    })
}

pub fn dereflect_grid(width: u32, height: u32) -> Option<DereflectGrid> {
    dereflect_grid_with(width, height, SHORT_EDGE_TILES)
}

/// The tiles the preview patch runs for a box of the photo (x0, y0, x1, y1 in its pixels): the
/// ones the box touches on the picture the step works on, as `PatchRunner._dereflect` finds
/// them.
pub fn tiles_touching(width: u32, height: u32, area: (u32, u32, u32, u32)) -> Vec<usize> {
    let Some(grid) = dereflect_grid(width, height) else {
        return Vec::new();
    };
    let (left, top, right, bottom) = area;
    let x0 = (f64::from(left) * (f64::from(grid.width) / f64::from(width))) as u32;
    let y0 = (f64::from(top) * (f64::from(grid.height) / f64::from(height))) as u32;
    let x1 = (u64::from(right) * u64::from(grid.width)).div_ceil(u64::from(width));
    let y1 = (u64::from(bottom) * u64::from(grid.height)).div_ceil(u64::from(height));
    let (x1, y1) = (
        x1.min(u64::from(grid.width)) as u32,
        y1.min(u64::from(grid.height)) as u32,
    );
    grid.tiles
        .iter()
        .enumerate()
        .filter(|(_, &(tx0, ty0, tx1, ty1))| tx0 < x1 && x0 < tx1 && ty0 < y1 && y0 < ty1)
        .map(|(index, _)| index)
        .collect()
}

/// How many tiles a photo of `width` x `height` takes, 0 without pixels.
pub fn dereflect_tiles(width: u32, height: u32) -> u32 {
    dereflect_grid(width, height).map_or(0, |grid| grid.tiles.len() as u32)
}

#[cfg(test)]
mod tests {
    use super::*;

    const GRID_FIXTURE: &str = include_str!("../../../tests/fixtures/dereflect_grid.json");

    #[test]
    fn the_grid_is_the_engines() {
        let fixture: serde_json::Value = serde_json::from_str(GRID_FIXTURE).unwrap();
        assert_eq!(fixture["schema_version"], 1);
        assert_eq!(fixture["short_edge"], SHORT_EDGE_TILES);
        let cases = fixture["cases"].as_array().unwrap();
        assert!(cases.len() >= 24);
        for case in cases {
            let number = |key: &str| u32::try_from(case[key].as_u64().unwrap()).unwrap();
            let grid = dereflect_grid_with(
                number("width"),
                number("height"),
                case["short_edge"].as_bool().unwrap(),
            )
            .unwrap();
            let tiles: Vec<(u32, u32, u32, u32)> = case["tiles"]
                .as_array()
                .unwrap()
                .iter()
                .map(|tile| {
                    let at = |index: usize| u32::try_from(tile[index].as_u64().unwrap()).unwrap();
                    (at(0), at(1), at(2), at(3))
                })
                .collect();
            assert_eq!(
                (grid.width, grid.height, grid.side, &grid.tiles),
                (
                    number("work_width"),
                    number("work_height"),
                    number("side"),
                    &tiles
                ),
                "{case}"
            );
        }
    }

    #[test]
    fn tiles_are_counted_for_the_time_a_job_takes() {
        assert_eq!(dereflect_tiles(1024, 768), 2);
        assert_eq!(dereflect_tiles(768, 768), 1);
        assert_eq!(dereflect_tiles(4032, 3024), 2);
        assert_eq!(dereflect_tiles(0, 768), 0);
        assert_eq!(
            dereflect_grid_with(4032, 3024, false).unwrap().tiles.len(),
            12
        );
    }

    #[test]
    fn a_square_touches_the_tiles_the_engine_runs_for_it() {
        // Tiles of 900 px at x 0 and 600 (tests/test_patch_preview.py, `glass`).
        assert_eq!(tiles_touching(1500, 900, (8, 0, 264, 254)), vec![0]);
        assert_eq!(tiles_touching(1500, 900, (608, 268, 864, 524)), vec![0, 1]);
        assert_eq!(tiles_touching(1500, 900, (1100, 0, 1356, 254)), vec![1]);
        // A small photo is enlarged first: 500 x 300 is worked on at 1280 x 768.
        assert_eq!(tiles_touching(500, 300, (0, 0, 100, 100)), vec![0]);
        assert_eq!(tiles_touching(500, 300, (400, 0, 500, 100)), vec![1]);
    }

    #[test]
    fn narrow_banner_images_are_bounded_like_the_engine() {
        let wide = dereflect_grid(5000, 1).unwrap();
        assert_eq!((wide.width, wide.height, wide.side), (8192, 768, 768));
        assert!(wide.tiles.len() <= 16);
        let tall = dereflect_grid(1, 5000).unwrap();
        assert_eq!((tall.width, tall.height, tall.side), (768, 8192, 768));
        assert!(tall.tiles.len() <= 16);
    }
}
