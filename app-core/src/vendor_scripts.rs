use std::path::Path;

const ANALYZE_PY: &str = include_str!("../analyzer/analyze.py");
const SERVER_PY: &str = include_str!("../analyzer/server.py");
const PIPELINE_PY: &str = include_str!("../analyzer/pipeline.py");
const KEY_DETECT_PY: &str = include_str!("../analyzer/key_detect.py");
const STEMS_PY: &str = include_str!("../analyzer/stems.py");
const TRANSCRIBE_PY: &str = include_str!("../analyzer/transcribe.py");
const ALIGN_PY: &str = include_str!("../analyzer/align.py");
const CTC_ALIGN_PY: &str = include_str!("../analyzer/ctc_align.py");
const QWEN_ALIGN_PY: &str = include_str!("../analyzer/qwen_align.py");
const WAV2VEC2_BERT_ALIGN_PY: &str = include_str!("../analyzer/wav2vec2_bert_align.py");
const WAV2VEC2_BERT_2PASS_PY: &str = include_str!("../analyzer/wav2vec2_bert_2pass.py");
const AUDIO_PY: &str = include_str!("../analyzer/audio.py");
const HALLUCINATION_PY: &str = include_str!("../analyzer/hallucination.py");
const LANGUAGE_PY: &str = include_str!("../analyzer/language.py");
const WHISPER_COMPAT_PY: &str = include_str!("../analyzer/whisper_compat.py");
const PARAKEET_PY: &str = include_str!("../analyzer/parakeet.py");
const GPU_PY: &str = include_str!("../analyzer/gpu.py");
const CJK_PY: &str = include_str!("../analyzer/cjk.py");
const RESOURCES_PY: &str = include_str!("../analyzer/resources.py");
const CHUNKED_EMISSIONS_PY: &str = include_str!("../analyzer/chunked_emissions.py");
const LRC_SYNC_PY: &str = include_str!("../analyzer/lrc_sync.py");
const TJ_TIMING_PY: &str = include_str!("../analyzer/tj_timing.py");
const TJ_TRANSCRIPT_PY: &str = include_str!("../analyzer/tj_transcript.py");
const AI_MODELS_PY: &str = include_str!("../analyzer/ai_models.py");
const LYRICS_FALLBACK_PY: &str = include_str!("../analyzer/lyrics_fallback.py");

const FILES: &[(&str, &str)] = &[
    ("analyze.py", ANALYZE_PY),
    ("server.py", SERVER_PY),
    ("pipeline.py", PIPELINE_PY),
    ("key_detect.py", KEY_DETECT_PY),
    ("stems.py", STEMS_PY),
    ("transcribe.py", TRANSCRIBE_PY),
    ("align.py", ALIGN_PY),
    ("ctc_align.py", CTC_ALIGN_PY),
    ("qwen_align.py", QWEN_ALIGN_PY),
    ("wav2vec2_bert_align.py", WAV2VEC2_BERT_ALIGN_PY),
    ("wav2vec2_bert_2pass.py", WAV2VEC2_BERT_2PASS_PY),
    ("audio.py", AUDIO_PY),
    ("hallucination.py", HALLUCINATION_PY),
    ("language.py", LANGUAGE_PY),
    ("whisper_compat.py", WHISPER_COMPAT_PY),
    ("parakeet.py", PARAKEET_PY),
    ("gpu.py", GPU_PY),
    ("cjk.py", CJK_PY),
    ("resources.py", RESOURCES_PY),
    ("chunked_emissions.py", CHUNKED_EMISSIONS_PY),
    ("lrc_sync.py", LRC_SYNC_PY),
    ("tj_timing.py", TJ_TIMING_PY),
    ("tj_transcript.py", TJ_TRANSCRIPT_PY),
    ("ai_models.py", AI_MODELS_PY),
    ("lyrics_fallback.py", LYRICS_FALLBACK_PY),
];

/// Writes the analyzer scripts into `dir`, at setup and on every start. A
/// script that already holds this version's text is left alone; a changed
/// one is replaced whole, so a full disk or a file held by a virus scanner
/// keeps the old script instead of leaving an empty or cut-off module that
/// failed every analysis until the next start.
pub(crate) fn write_scripts(dir: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(dir)?;

    for (name, content) in FILES {
        let path = dir.join(name);
        if std::fs::read(&path).is_ok_and(|current| current == content.as_bytes()) {
            continue;
        }
        crate::config::write_atomic(&path, content.as_bytes())?;
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;
    use std::path::PathBuf;

    use super::FILES;

    /// `song_finder.py` runs in its own environment and ships through
    /// `song_finder::env`; setup runs `damaged_packages.py` from memory.
    const SHIPPED_ELSEWHERE: [&str; 2] = ["song_finder.py", "damaged_packages.py"];

    fn analyzer_dir() -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("analyzer")
    }

    fn shipped() -> BTreeSet<String> {
        FILES.iter().map(|(name, _)| (*name).to_string()).collect()
    }

    /// Module names a Python file imports (`import a, b`, `from a import x`),
    /// at any indentation; relative and dotted imports give their first part.
    fn imported_modules(source: &str) -> BTreeSet<String> {
        let mut modules = BTreeSet::new();
        for line in source.lines() {
            let line = line.trim_start();
            let names: Vec<&str> = if let Some(rest) = line.strip_prefix("import ") {
                rest.split(',').collect()
            } else if let Some(rest) = line.strip_prefix("from ") {
                rest.split_whitespace().next().into_iter().collect()
            } else {
                continue;
            };
            for name in names {
                let module = name
                    .split_whitespace()
                    .next()
                    .unwrap_or_default()
                    .split('.')
                    .next()
                    .unwrap_or_default();
                if !module.is_empty() {
                    modules.insert(module.to_string());
                }
            }
        }
        modules
    }

    #[test]
    fn every_analyzer_module_is_shipped() {
        let shipped = shipped();
        let mut missing = Vec::new();
        for entry in std::fs::read_dir(analyzer_dir()).expect("analyzer dir") {
            let path = entry.expect("dir entry").path();
            let Some(name) = path.file_name().and_then(|name| name.to_str()) else {
                continue;
            };
            if path.is_file()
                && name.ends_with(".py")
                && !SHIPPED_ELSEWHERE.contains(&name)
                && !shipped.contains(name)
            {
                missing.push(name.to_string());
            }
        }
        assert!(
            missing.is_empty(),
            "analyzer modules missing from vendor_scripts::FILES: {missing:?}"
        );
    }

    #[test]
    fn every_local_import_of_a_shipped_module_is_shipped() {
        let dir = analyzer_dir();
        let shipped = shipped();
        let mut missing = Vec::new();
        for (name, source) in FILES {
            for module in imported_modules(source) {
                let file = format!("{module}.py");
                if dir.join(&file).is_file() && !shipped.contains(&file) {
                    missing.push(format!("{name} imports {file}"));
                }
            }
        }
        assert!(missing.is_empty(), "not shipped: {missing:?}");
    }

    #[test]
    fn import_parser_reads_the_usual_forms() {
        let source = "import json\nimport cjk, os.path as p\n    from tj_timing import x\nfrom align import (a,\n";
        let modules: Vec<String> = imported_modules(source).into_iter().collect();
        assert_eq!(modules, ["align", "cjk", "json", "os", "tj_timing"]);
    }

    #[test]
    fn only_scripts_that_changed_are_written_again() {
        let dir = std::env::temp_dir().join(format!(
            "nightingale-scripts-{}-{:08x}",
            std::process::id(),
            rand::random::<u32>()
        ));
        super::write_scripts(&dir).expect("first write");
        let long_ago = std::time::SystemTime::UNIX_EPOCH + std::time::Duration::from_secs(1 << 30);
        for (name, _) in FILES {
            std::fs::File::options()
                .write(true)
                .open(dir.join(name))
                .and_then(|file| file.set_modified(long_ago))
                .expect("set mtime");
        }
        // Left cut short by an older version's plain write.
        std::fs::write(dir.join("server.py"), "").expect("truncate");

        super::write_scripts(&dir).expect("second write");

        let modified = |name: &str| {
            std::fs::metadata(dir.join(name))
                .and_then(|meta| meta.modified())
                .expect("mtime")
        };
        assert_eq!(
            modified("analyze.py"),
            long_ago,
            "unchanged script rewritten"
        );
        assert_eq!(
            std::fs::read_to_string(dir.join("server.py")).expect("server.py"),
            super::SERVER_PY
        );
        let names: BTreeSet<String> = std::fs::read_dir(&dir)
            .expect("dir")
            .map(|entry| {
                entry
                    .expect("entry")
                    .file_name()
                    .to_string_lossy()
                    .into_owned()
            })
            .collect();
        assert_eq!(names, shipped(), "no temporary file is left behind");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn tj_timing_modules_are_shipped() {
        let shipped = shipped();
        for name in [
            "tj_timing.py",
            "tj_transcript.py",
            "lrc_sync.py",
            "resources.py",
            "chunked_emissions.py",
        ] {
            assert!(shipped.contains(name), "{name}");
        }
    }
}
