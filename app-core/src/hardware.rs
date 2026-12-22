//! What this PC analyses songs with, and the Whisper beam and batch size that
//! suits it: the "set by this PC's power" option on the settings page.

use std::sync::OnceLock;

use serde::Serialize;
use ts_rs::TS;

use crate::config::AppConfig;
use crate::vendor;

/// The hardware found here and the beam and batch size picked for it.
#[derive(Debug, Clone, PartialEq, Serialize, TS)]
#[ts(export)]
pub struct AnalysisTuning {
    pub cpu_name: Option<String>,
    pub cpu_threads: u32,
    /// Installed memory in GiB, `None` where it can't be read.
    pub memory_gib: Option<f64>,
    /// The NVIDIA card Whisper runs on, `None` when it runs on the CPU.
    pub gpu_name: Option<String>,
    pub gpu_memory_gib: Option<f64>,
    pub beam_size: u32,
    pub batch_size: u32,
}

#[derive(Debug, Clone, PartialEq)]
struct Gpu {
    name: String,
    memory_gib: Option<f64>,
}

#[derive(Debug, Clone, PartialEq)]
struct Hardware {
    cpu_name: Option<String>,
    cpu_threads: u32,
    /// Whether the CPU has the vector instructions Whisper's 8-bit math needs
    /// to run at a usable speed (AVX2; every 64-bit ARM CPU has its own).
    cpu_has_fast_vectors: bool,
    memory_gib: Option<f64>,
    gpu: Option<Gpu>,
}

/// Beam size, then batch size, for Whisper.
type WhisperLoad = (u32, u32);

/// The lightest settings, for PCs that would otherwise run out of memory or
/// take far too long.
const LIGHTEST: WhisperLoad = (2, 1);

impl Hardware {
    fn detect() -> Self {
        Self {
            cpu_name: cpu_name(),
            cpu_threads: std::thread::available_parallelism().map_or(1, |threads| {
                u32::try_from(threads.get()).unwrap_or(u32::MAX)
            }),
            cpu_has_fast_vectors: cpu_has_fast_vectors(),
            memory_gib: vendor::total_memory_gib(),
            gpu: vendor::nvidia_gpu_query().map(|output| parse_nvidia_gpus(&output)),
        }
    }

    fn whisper_load(&self) -> WhisperLoad {
        match &self.gpu {
            Some(gpu) => gpu_load(gpu.memory_gib),
            None => self.cpu_load(),
        }
    }

    /// Whisper on the CPU, where memory is what runs out. Beam 5 took about
    /// as long as beam 2 there. A larger batch was no faster on 4 threads (a
    /// 4-minute song took 31 s with batches of 1, 4 and 8) and adds about
    /// 0.2 GB per step, so only PCs with more threads and memory to spare get
    /// one, never above what `resources.py` allows on that many threads.
    fn cpu_load(&self) -> WhisperLoad {
        let memory_gib = self.memory_gib.unwrap_or_default();
        if !self.cpu_has_fast_vectors || memory_gib < 15.0 {
            LIGHTEST
        } else if (6..=24).contains(&self.cpu_threads) {
            (5, 2)
        } else {
            (5, 1)
        }
    }

    fn tuning(&self) -> AnalysisTuning {
        let (beam_size, batch_size) = self.whisper_load();
        AnalysisTuning {
            cpu_name: self.cpu_name.clone(),
            cpu_threads: self.cpu_threads,
            memory_gib: self.memory_gib,
            gpu_name: self.gpu.as_ref().map(|gpu| gpu.name.clone()),
            gpu_memory_gib: self.gpu.as_ref().and_then(|gpu| gpu.memory_gib),
            beam_size,
            batch_size,
        }
    }
}

/// Whisper on an NVIDIA card, sized for the largest model: large-v2 with beam 5
/// takes about 4.5 GB, and 6.1 GB with batches of 8 (faster-whisper's own
/// benchmark). A card whose memory can't be read gets a careful middle.
fn gpu_load(memory_gib: Option<f64>) -> WhisperLoad {
    match memory_gib {
        None => (5, 4),
        Some(gib) if gib < 5.5 => LIGHTEST,
        Some(gib) if gib < 7.5 => (5, 4),
        Some(gib) if gib < 11.0 => (5, 8),
        Some(gib) if gib < 15.0 => (8, 12),
        Some(_) => (8, 16),
    }
}

/// The card with the most memory in `nvidia-smi`'s `name, MiB` lines.
fn parse_nvidia_gpus(output: &str) -> Gpu {
    output
        .lines()
        .filter_map(|line| line.rsplit_once(','))
        .map(|(name, memory)| Gpu {
            name: name.trim().to_string(),
            memory_gib: memory
                .trim()
                .parse::<f64>()
                .ok()
                .filter(|mib| *mib > 0.0)
                .map(|mib| mib / 1024.0),
        })
        .reduce(|best, gpu| {
            if gpu.memory_gib > best.memory_gib {
                gpu
            } else {
                best
            }
        })
        .unwrap_or_else(|| Gpu {
            name: "NVIDIA".to_string(),
            memory_gib: None,
        })
}

/// The CPU's own name, e.g. "13th Gen Intel(R) Core(TM) i7-13700".
#[cfg(target_arch = "x86_64")]
fn cpu_name() -> Option<String> {
    use std::arch::x86_64::__cpuid;

    const HIGHEST_EXTENDED_LEAF: u32 = 0x8000_0000;
    const NAME_LEAVES: std::ops::RangeInclusive<u32> = 0x8000_0002..=0x8000_0004;

    if __cpuid(HIGHEST_EXTENDED_LEAF).eax < *NAME_LEAVES.end() {
        return None;
    }
    let bytes: Vec<u8> = NAME_LEAVES
        .map(__cpuid)
        .flat_map(|part| [part.eax, part.ebx, part.ecx, part.edx])
        .flat_map(u32::to_le_bytes)
        .take_while(|byte| *byte != 0)
        .collect();
    let name = String::from_utf8_lossy(&bytes)
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    (!name.is_empty()).then_some(name)
}

#[cfg(not(target_arch = "x86_64"))]
fn cpu_name() -> Option<String> {
    None
}

fn cpu_has_fast_vectors() -> bool {
    #[cfg(target_arch = "x86_64")]
    {
        std::arch::is_x86_feature_detected!("avx2")
    }

    #[cfg(not(target_arch = "x86_64"))]
    {
        true
    }
}

/// This PC's hardware. It can't change while the app runs, so it is read once.
fn hardware() -> &'static Hardware {
    static HARDWARE: OnceLock<Hardware> = OnceLock::new();
    HARDWARE.get_or_init(Hardware::detect)
}

/// The hardware found here and the beam and batch size that suit it.
pub fn analysis_tuning() -> AnalysisTuning {
    hardware().tuning()
}

/// The beam and batch size a song is analysed with: this PC's own when the
/// option is on, the saved ones otherwise.
pub(crate) fn whisper_load(config: &AppConfig) -> WhisperLoad {
    config.whisper_load(|| hardware().whisper_load())
}

#[cfg(test)]
mod tests {
    use super::{Gpu, Hardware, cpu_name, parse_nvidia_gpus};

    fn cpu_pc(threads: u32, memory_gib: Option<f64>) -> Hardware {
        Hardware {
            cpu_name: None,
            cpu_threads: threads,
            cpu_has_fast_vectors: true,
            memory_gib,
            gpu: None,
        }
    }

    fn gpu_pc(memory_gib: Option<f64>) -> Hardware {
        Hardware {
            gpu: Some(Gpu {
                name: "NVIDIA GeForce RTX".to_string(),
                memory_gib,
            }),
            ..cpu_pc(16, Some(31.7))
        }
    }

    #[test]
    fn cpu_only_pcs() {
        // i3-12100 with 8 GB (the car PC), i5-12400 with 16 GB, i7-13700 with 32 GB.
        assert_eq!(cpu_pc(8, Some(7.7)).whisper_load(), (2, 1));
        assert_eq!(cpu_pc(12, Some(15.7)).whisper_load(), (5, 2));
        assert_eq!(cpu_pc(24, Some(31.75)).whisper_load(), (5, 2));
        // Plenty of cores do not make up for little memory, nor the reverse.
        assert_eq!(cpu_pc(24, Some(7.7)).whisper_load(), (2, 1));
        assert_eq!(cpu_pc(4, Some(31.75)).whisper_load(), (5, 1));
    }

    #[test]
    fn unknown_memory_and_old_cpus_get_the_lightest_settings() {
        assert_eq!(cpu_pc(24, None).whisper_load(), (2, 1));
        let old = Hardware {
            cpu_has_fast_vectors: false,
            ..cpu_pc(16, Some(31.75))
        };
        assert_eq!(old.whisper_load(), (2, 1));
    }

    #[test]
    fn gpus_by_memory() {
        for (memory_gib, load) in [
            (Some(3.9), (2, 1)),
            (Some(6.0), (5, 4)),
            (Some(8.0), (5, 8)),
            (Some(11.94), (8, 12)),
            (Some(15.99), (8, 16)),
            (Some(24.0), (8, 16)),
            (None, (5, 4)),
        ] {
            assert_eq!(gpu_pc(memory_gib).whisper_load(), load, "{memory_gib:?}");
        }
    }

    #[test]
    fn a_batch_no_larger_than_the_analyzer_runs_on_a_cpu() {
        for threads in 1..=128 {
            // `cpu_whisper_batch` in `resources.py`, on a CPU without
            // hyper-threading, where the analyzer uses every thread.
            let most = (48 / threads).clamp(1, 4);
            for memory_gib in [2.0, 7.7, 15.7, 31.7, 63.7, 255.0] {
                let (_, batch) = cpu_pc(threads, Some(memory_gib)).whisper_load();
                assert!((1..=most).contains(&batch), "{threads} threads: {batch}");
            }
        }
    }

    #[test]
    fn reads_nvidia_smi() {
        assert_eq!(
            parse_nvidia_gpus("NVIDIA GeForce RTX 5070, 12227\r\n"),
            Gpu {
                name: "NVIDIA GeForce RTX 5070".to_string(),
                memory_gib: Some(12227.0 / 1024.0),
            }
        );
        // Two cards: the one with more memory.
        assert_eq!(
            parse_nvidia_gpus("NVIDIA T400, 2048\nNVIDIA RTX A4000, 16376\n").name,
            "NVIDIA RTX A4000"
        );
        assert_eq!(
            parse_nvidia_gpus("NVIDIA Tegra, [N/A]\n"),
            Gpu {
                name: "NVIDIA Tegra".to_string(),
                memory_gib: None,
            }
        );
        // An old driver that does not know the query still has a card.
        assert_eq!(parse_nvidia_gpus("").memory_gib, None);
        assert_eq!(parse_nvidia_gpus("").name, "NVIDIA");
    }

    #[test]
    fn cpu_name_is_trimmed_text() {
        if let Some(name) = cpu_name() {
            assert!(!name.is_empty());
            assert_eq!(name, name.split_whitespace().collect::<Vec<_>>().join(" "));
            assert!(!name.contains('\0'));
        }
    }
}
