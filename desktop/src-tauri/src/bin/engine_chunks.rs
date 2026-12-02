//! CLI helper for building and verifying LocalSR engine chunk stores (step 1 of
//! `docs/design/delta-updates.md`) and verifying macOS app archives against signed engine file
//! lists (step 0 release gate).

use std::{
    env,
    fs::File,
    io::Read,
    path::{Path, PathBuf},
    process::ExitCode,
};

use localsr_next_lib::{
    app_archive_engine,
    engine_chunks::{
        self, ChunkingParams, DEFAULT_AVG_CHUNK, DEFAULT_MAX_CHUNK, DEFAULT_MIN_CHUNK,
        DEFAULT_PACK_TARGET_BYTES, DEFAULT_ZSTD_LEVEL,
    },
};
use sha2::{Digest, Sha256};

fn usage() -> &'static str {
    "Usage:\n\
     \x20 engine-chunks build --engine-dir <dir> --engine-files <json> --out-dir <dir> --stem <stem> \\\n\
     \x20   [--pack-target-bytes <n>] [--zstd-level <n>] [--min <n> --avg <n> --max <n>]\n\
     \x20 engine-chunks verify --index <file.engine-chunks.json.zst> --engine-files <json> --packs-dir <dir>\n\
     \x20 engine-chunks verify-app-archive --archive <app.tar.gz> --engine-files <json>"
}

fn take_flag(args: &[String], index: &mut usize, name: &str) -> Result<String, String> {
    let Some(value) = args.get(*index + 1) else {
        return Err(format!("missing value for {name}"));
    };
    *index += 2;
    Ok(value.clone())
}

fn parse_u64(value: &str, name: &str) -> Result<u64, String> {
    value
        .parse::<u64>()
        .map_err(|_| format!("invalid integer for {name}: {value}"))
}

fn parse_usize(value: &str, name: &str) -> Result<usize, String> {
    value
        .parse::<usize>()
        .map_err(|_| format!("invalid integer for {name}: {value}"))
}

fn parse_i32(value: &str, name: &str) -> Result<i32, String> {
    value
        .parse::<i32>()
        .map_err(|_| format!("invalid integer for {name}: {value}"))
}

fn cmd_build(args: &[String]) -> Result<(), String> {
    let mut engine_dir: Option<PathBuf> = None;
    let mut engine_files: Option<PathBuf> = None;
    let mut out_dir: Option<PathBuf> = None;
    let mut stem: Option<String> = None;
    let mut pack_target = DEFAULT_PACK_TARGET_BYTES;
    let mut zstd_level = DEFAULT_ZSTD_LEVEL;
    let mut params = ChunkingParams {
        min: DEFAULT_MIN_CHUNK,
        avg: DEFAULT_AVG_CHUNK,
        max: DEFAULT_MAX_CHUNK,
        ..ChunkingParams::default()
    };

    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--engine-dir" => {
                engine_dir = Some(PathBuf::from(take_flag(args, &mut i, "--engine-dir")?))
            }
            "--engine-files" => {
                engine_files = Some(PathBuf::from(take_flag(args, &mut i, "--engine-files")?))
            }
            "--out-dir" => out_dir = Some(PathBuf::from(take_flag(args, &mut i, "--out-dir")?)),
            "--stem" => stem = Some(take_flag(args, &mut i, "--stem")?),
            "--pack-target-bytes" => {
                pack_target = parse_u64(
                    &take_flag(args, &mut i, "--pack-target-bytes")?,
                    "--pack-target-bytes",
                )?
            }
            "--zstd-level" => {
                zstd_level = parse_i32(&take_flag(args, &mut i, "--zstd-level")?, "--zstd-level")?
            }
            "--min" => params.min = parse_usize(&take_flag(args, &mut i, "--min")?, "--min")?,
            "--avg" => params.avg = parse_usize(&take_flag(args, &mut i, "--avg")?, "--avg")?,
            "--max" => params.max = parse_usize(&take_flag(args, &mut i, "--max")?, "--max")?,
            other => return Err(format!("unknown flag: {other}")),
        }
    }

    let engine_dir = engine_dir.ok_or_else(|| "missing --engine-dir".to_owned())?;
    let engine_files = engine_files.ok_or_else(|| "missing --engine-files".to_owned())?;
    let out_dir = out_dir.ok_or_else(|| "missing --out-dir".to_owned())?;
    let stem = stem.ok_or_else(|| "missing --stem".to_owned())?;

    let built = engine_chunks::build_chunk_store(
        &engine_dir,
        &engine_files,
        &out_dir,
        &stem,
        params,
        zstd_level,
        pack_target,
    )
    .map_err(|e| e.to_string())?;

    let packs_json: Vec<serde_json::Value> = built
        .index
        .packs
        .iter()
        .zip(&built.pack_paths)
        .map(|(meta, path)| {
            let mut file = File::open(path).map_err(|e| e.to_string())?;
            let mut hasher = Sha256::new();
            let mut buf = vec![0u8; 1024 * 1024];
            loop {
                let n = file.read(&mut buf).map_err(|e| e.to_string())?;
                if n == 0 {
                    break;
                }
                hasher.update(&buf[..n]);
            }
            let digest: String = hasher
                .finalize()
                .iter()
                .map(|byte| format!("{byte:02x}"))
                .collect();
            Ok(serde_json::json!({
                "name": meta.name,
                "path": path,
                "size": meta.size,
                "sha256": digest,
            }))
        })
        .collect::<Result<Vec<_>, String>>()?;

    let summary = serde_json::json!({
        "index_path": built.index_path,
        "index_name": built.index_path.file_name().and_then(|n| n.to_str()),
        "index_size": built.index_size,
        "index_sha256": built.index_sha256,
        "chunk_count": built.index.chunks.len(),
        "file_count": built.index.files.len(),
        "total_pack_bytes": built.index.packs.iter().map(|p| p.size).sum::<u64>(),
        "packs": packs_json,
    });
    println!(
        "{}",
        serde_json::to_string_pretty(&summary).map_err(|e| e.to_string())?
    );
    Ok(())
}

fn cmd_verify(args: &[String]) -> Result<(), String> {
    let mut index_path: Option<PathBuf> = None;
    let mut engine_files: Option<PathBuf> = None;
    let mut packs_dir: Option<PathBuf> = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--index" => index_path = Some(PathBuf::from(take_flag(args, &mut i, "--index")?)),
            "--engine-files" => {
                engine_files = Some(PathBuf::from(take_flag(args, &mut i, "--engine-files")?))
            }
            "--packs-dir" => {
                packs_dir = Some(PathBuf::from(take_flag(args, &mut i, "--packs-dir")?))
            }
            other => return Err(format!("unknown flag: {other}")),
        }
    }
    let index_path = index_path.ok_or_else(|| "missing --index".to_owned())?;
    let engine_files = engine_files.ok_or_else(|| "missing --engine-files".to_owned())?;
    let packs_dir = packs_dir.ok_or_else(|| "missing --packs-dir".to_owned())?;

    let index = engine_chunks::verify_chunk_store_files(&index_path, &engine_files, &packs_dir)
        .map_err(|e| e.to_string())?;
    let summary = serde_json::json!({
        "ok": true,
        "engine_id": index.engine_id,
        "packs": index.packs.len(),
        "chunks": index.chunks.len(),
        "files": index.files.len(),
    });
    println!(
        "{}",
        serde_json::to_string(&summary).map_err(|e| e.to_string())?
    );
    Ok(())
}

fn cmd_verify_app_archive(args: &[String]) -> Result<(), String> {
    let mut archive: Option<PathBuf> = None;
    let mut engine_files: Option<PathBuf> = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--archive" => archive = Some(PathBuf::from(take_flag(args, &mut i, "--archive")?)),
            "--engine-files" => {
                engine_files = Some(PathBuf::from(take_flag(args, &mut i, "--engine-files")?))
            }
            other => return Err(format!("unknown flag: {other}")),
        }
    }
    let archive = archive.ok_or_else(|| "missing --archive".to_owned())?;
    let engine_files = engine_files.ok_or_else(|| "missing --engine-files".to_owned())?;
    verify_archive_pair(&archive, &engine_files)
}

fn verify_archive_pair(archive: &Path, engine_files: &Path) -> Result<(), String> {
    app_archive_engine::verify_app_archive_against_list_file(archive, engine_files)
        .map_err(|e| e.to_string())?;
    println!("{{\"ok\":true}}");
    Ok(())
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    let result = match args.first().map(String::as_str) {
        Some("build") => cmd_build(&args[1..]),
        Some("verify") => cmd_verify(&args[1..]),
        Some("verify-app-archive") => cmd_verify_app_archive(&args[1..]),
        Some("-h" | "--help") | None => {
            println!("{}", usage());
            return ExitCode::SUCCESS;
        }
        Some(other) => Err(format!("unknown subcommand: {other}\n{}", usage())),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("engine-chunks: {message}");
            ExitCode::FAILURE
        }
    }
}
