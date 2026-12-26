//! Bounded kernel diagnostics requested explicitly by Copy diagnostics.
use std::{
    collections::VecDeque,
    io::Read,
    process::{Command, Stdio},
    time::Duration,
};

const TIME_LIMIT: Duration = Duration::from_secs(2);
const READ_LIMIT: u64 = 64 * 1024;
const MAX_FAULTS: usize = 24;

#[cfg(target_os = "linux")]
pub(crate) fn amdgpu_kernel_faults() -> Vec<String> {
    let mut journal = crate::host_open::host_command("journalctl");
    journal.args([
        "-k",
        "-b",
        "--no-pager",
        "--quiet",
        "--output=cat",
        "--lines=64",
        "--grep=(?i)amdgpu.*(fault|reset|timed? ?out|timeout)",
    ]);
    collect_kernel_faults(journal)
}

fn collect_kernel_faults(mut command: Command) -> Vec<String> {
    let Ok(mut child) = command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
    else {
        return Vec::new();
    };
    let Some(stdout) = child.stdout.take() else {
        return Vec::new();
    };
    let (send, receive) = std::sync::mpsc::sync_channel(1);
    // A separate reader keeps the collection deadline independent of pipe I/O.
    std::thread::spawn(move || {
        let mut output = Vec::new();
        if stdout.take(READ_LIMIT).read_to_end(&mut output).is_ok() {
            let _ = send.send(output);
        }
    });
    let deadline = std::time::Instant::now() + TIME_LIMIT;
    let output = receive.recv_timeout(TIME_LIMIT);
    while std::time::Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(status)) => {
                return match output {
                    Ok(bytes) if status.success() => {
                        parse_kernel_faults(&String::from_utf8_lossy(&bytes))
                    }
                    _ => Vec::new(),
                };
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(10)),
            Err(_) => break,
        }
    }
    let _ = child.kill();
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Vec::new()
}

fn parse_kernel_faults(journal: &str) -> Vec<String> {
    let mut faults = VecDeque::with_capacity(MAX_FAULTS);
    for line in journal.lines() {
        let lower = line.to_ascii_lowercase();
        let Some((start, _)) = lower.match_indices("amdgpu").find(|(index, _)| {
            let before = lower[..*index].chars().next_back();
            let after = lower[*index + "amdgpu".len()..].chars().next();
            !before.is_some_and(|c| c.is_alphanumeric() || "_-".contains(c))
                && !after.is_some_and(|c| c.is_alphanumeric() || "-".contains(c))
        }) else {
            continue;
        };
        let message = &line[start..];
        // Exclude any journal prefix (which can include the machine name) and
        // omit the path and following text even if the path contains spaces.
        let private = message.find(['/', '\\']).map(|slash| {
            message[..slash]
                .rfind(char::is_whitespace)
                .map_or(0, |space| space + 1)
        });
        let detail = &message[..private.unwrap_or(message.len())];
        let lower = detail.to_ascii_lowercase();
        if ![
            "fault",
            "reset",
            "timeout",
            "timedout",
            "timed out",
            "time out",
        ]
        .iter()
        .any(|word| lower.contains(word))
        {
            continue;
        }
        if faults.len() == MAX_FAULTS {
            faults.pop_front();
        }
        let redacted = crate::crash_reports::redact(detail.trim_end());
        if private.is_some() {
            faults.push_back(format!("{redacted} <path>"));
        } else {
            faults.push_back(redacted);
        }
    }
    faults.into()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lifecycle_kernel_faults_omit_machine_and_paths_and_keep_the_most_recent_faults() {
        let sample = "Dec 14 private-host kernel: amdgpu 0000:03:00.0: ring gfx timeout /home/alice/private folder/file\n\
                      private-host kernel: amdgpu 0000:03:00.0: GPU reset succeeded\n\
                      private-host kernel: amdgpu 0000:03:00.0: firmware loaded\n\
                      private-host kernel: unrelated GPU fault";
        assert_eq!(
            parse_kernel_faults(sample),
            [
                "amdgpu 0000:03:00.0: ring gfx timeout <path>",
                "amdgpu 0000:03:00.0: GPU reset succeeded",
            ]
        );
        let mut command = Command::new("sh");
        command.args(["-c", "printf '%s\\n' \"$1\"", "journal-test", sample]);
        assert_eq!(collect_kernel_faults(command), parse_kernel_faults(sample));
        assert_eq!(
            parse_kernel_faults(&"amdgpu reset\n".repeat(100)).len(),
            MAX_FAULTS
        );
    }

    #[test]
    fn lifecycle_failed_journal_command_yields_no_faults_even_if_it_printed_some() {
        let mut command = Command::new("sh");
        command.args([
            "-c",
            "echo 'amdgpu reset'; echo 'Permission denied' >&2; exit 1",
        ]);
        assert!(collect_kernel_faults(command).is_empty());
    }
}
