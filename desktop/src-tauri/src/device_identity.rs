//! A saved DirectML pick names its adapter by position (`directml:N`, the DXGI enumeration
//! index). Windows reorders adapters (a driver update, an eGPU, the primary display), so a
//! pick would move to another adapter unnoticed. The pick is saved with the adapter's
//! identity (`DeviceInfo::identity`: vendor, device, subsystem and revision ids and the
//! description) and found again by it on every capability report.

use crate::types::{CapabilityInfo, DeviceInfo, UiSettings};

/// What `reconcile_device_identity` did to the saved pick.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Remap {
    /// The pick still names the same adapter, or there is nothing to compare.
    Unchanged,
    /// A pick saved before identities existed took the identity of the adapter it names now.
    Recorded,
    /// The adapter now has another index; the pick follows it.
    Moved,
    /// The adapter is gone; the choice is Automatic again and the settings say which adapter.
    Lost,
}

fn is_directml(device: &DeviceInfo) -> bool {
    device.id.starts_with("directml:") && device.device_type != "npu"
}

/// The adapter's description without the identity's ids and its `#2` copy marker.
pub fn identity_name(identity: &str) -> String {
    let description = identity.split_once('|').map_or(identity, |(_, name)| name);
    description
        .rsplit_once('#')
        .filter(|(_, copy)| copy.chars().all(|c| c.is_ascii_digit()))
        .map_or(description, |(name, _)| name)
        .to_owned()
}

/// Follow a hand-picked DirectML adapter to its current index, or fall back to Automatic.
/// Call it with every capability report, before the Automatic choice is resolved.
pub fn reconcile_device_identity(
    settings: &mut UiSettings,
    capabilities: &CapabilityInfo,
) -> Remap {
    let hand_picked_directml =
        !settings.automatic_device && settings.device_id.starts_with("directml:");
    if !hand_picked_directml {
        // Automatic, the CPU and the other engines name no adapter by position.
        settings.device_identity.clear();
        return Remap::Unchanged;
    }
    let listed: Vec<&DeviceInfo> = capabilities
        .devices
        .iter()
        .filter(|device| is_directml(device) && device.identity.is_some())
        .collect();
    if listed.is_empty() {
        return Remap::Unchanged;
    }
    let at_index = capabilities
        .devices
        .iter()
        .find(|device| device.id == settings.device_id && is_directml(device));
    if settings.device_identity.is_empty() {
        // Saved before identities existed: the pick is whatever the index names now.
        return match at_index.and_then(|device| device.identity.clone()) {
            Some(identity) => {
                settings.device_identity = identity;
                Remap::Recorded
            }
            None => Remap::Unchanged,
        };
    }
    if at_index.is_some_and(|device| device.identity.as_deref() == Some(&settings.device_identity))
    {
        return Remap::Unchanged;
    }
    if let Some(device) = listed
        .iter()
        .find(|device| device.identity.as_deref() == Some(&settings.device_identity))
    {
        settings.device_id.clone_from(&device.id);
        return Remap::Moved;
    }
    settings.device_pick_lost = identity_name(&settings.device_identity);
    settings.device_identity.clear();
    settings.automatic_device = true;
    settings.device_id = capabilities
        .device_choice
        .as_ref()
        .map(|choice| choice.device_id.clone())
        .filter(|id| capabilities.devices.iter().any(|device| &device.id == id))
        .unwrap_or_else(|| "cpu".into());
    Remap::Lost
}

/// The host owns the identity and the note: a save from the window keeps them, and a pick
/// the user changed records the identity of the adapter it names (or clears both).
pub fn carry_device_identity(
    current: &UiSettings,
    incoming: &mut UiSettings,
    capabilities: &CapabilityInfo,
) {
    incoming
        .device_identity
        .clone_from(&current.device_identity);
    incoming
        .device_pick_lost
        .clone_from(&current.device_pick_lost);
    if incoming.device_id == current.device_id
        && incoming.automatic_device == current.automatic_device
    {
        return;
    }
    incoming.device_pick_lost.clear();
    incoming.device_identity = match capabilities
        .devices
        .iter()
        .find(|device| device.id == incoming.device_id && is_directml(device))
    {
        Some(device) if !incoming.automatic_device => device.identity.clone().unwrap_or_default(),
        _ => String::new(),
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    const INTEL: &str = "8086:0416:05f31028:06|Intel(R) HD Graphics 4600";
    const NVIDIA: &str = "10de:1391:05f31028:a2|NVIDIA GeForce GTX 850M";

    fn adapter(index: usize, name: &str, identity: Option<&str>) -> DeviceInfo {
        DeviceInfo {
            id: format!("directml:{index}"),
            device_type: "directml".into(),
            name: format!("{name} (DirectML)"),
            identity: identity.map(str::to_owned),
            ..DeviceInfo::default()
        }
    }

    fn cpu() -> DeviceInfo {
        DeviceInfo {
            id: "cpu".into(),
            device_type: "cpu".into(),
            name: "CPU".into(),
            ..DeviceInfo::default()
        }
    }

    fn capabilities(devices: Vec<DeviceInfo>) -> CapabilityInfo {
        CapabilityInfo {
            devices,
            ..CapabilityInfo::default()
        }
    }

    fn picked(device_id: &str, identity: &str) -> UiSettings {
        UiSettings {
            automatic_device: false,
            device_id: device_id.into(),
            device_identity: identity.into(),
            ..UiSettings::default()
        }
    }

    #[test]
    fn a_pick_follows_its_adapter_when_windows_reorders_them() {
        let mut settings = picked("directml:1", NVIDIA);
        let caps = capabilities(vec![
            cpu(),
            adapter(0, "NVIDIA GeForce GTX 850M", Some(NVIDIA)),
            adapter(1, "Intel(R) HD Graphics 4600", Some(INTEL)),
        ]);
        assert_eq!(
            reconcile_device_identity(&mut settings, &caps),
            Remap::Moved
        );
        assert_eq!(settings.device_id, "directml:0");
        assert_eq!(settings.device_identity, NVIDIA);
        assert!(!settings.automatic_device);
        assert!(settings.device_pick_lost.is_empty());
    }

    #[test]
    fn a_pick_from_before_identities_records_the_adapter_it_names_now() {
        let mut settings = picked("directml:1", "");
        let caps = capabilities(vec![
            cpu(),
            adapter(0, "Intel(R) HD Graphics 4600", Some(INTEL)),
            adapter(1, "NVIDIA GeForce GTX 850M", Some(NVIDIA)),
        ]);
        assert_eq!(
            reconcile_device_identity(&mut settings, &caps),
            Remap::Recorded
        );
        assert_eq!(settings.device_id, "directml:1");
        assert_eq!(settings.device_identity, NVIDIA);
    }

    #[test]
    fn a_missing_adapter_becomes_automatic_with_a_note_never_another_adapter() {
        let mut settings = picked("directml:1", NVIDIA);
        // The eGPU is unplugged: the iGPU is now the only adapter and sits at index 0, and
        // index 1 does not exist. With the index reused by another card it would be the same.
        let caps = capabilities(vec![
            cpu(),
            adapter(0, "Intel(R) HD Graphics 4600", Some(INTEL)),
            adapter(
                1,
                "AMD Radeon RX 6600",
                Some("1002:73ff:00000000:c7|AMD Radeon RX 6600"),
            ),
        ]);
        assert_eq!(reconcile_device_identity(&mut settings, &caps), Remap::Lost);
        assert!(settings.automatic_device);
        assert!(settings.device_identity.is_empty());
        assert_eq!(settings.device_pick_lost, "NVIDIA GeForce GTX 850M");
    }

    #[test]
    fn a_pick_stays_saved_while_no_adapter_is_listed_to_compare() {
        // The DirectML engine is not running or lists no identities: nothing to compare.
        for devices in [
            vec![cpu()],
            vec![cpu(), adapter(1, "Intel(R) HD Graphics 4600", None)],
        ] {
            let mut settings = picked("directml:1", NVIDIA);
            assert_eq!(
                reconcile_device_identity(&mut settings, &capabilities(devices)),
                Remap::Unchanged
            );
            assert_eq!(settings.device_id, "directml:1");
            assert_eq!(settings.device_identity, NVIDIA);
            assert!(!settings.automatic_device);
            assert!(settings.device_pick_lost.is_empty());
        }
    }

    #[test]
    fn an_unchanged_order_changes_nothing() {
        let mut settings = picked("directml:1", NVIDIA);
        let caps = capabilities(vec![
            cpu(),
            adapter(0, "Intel(R) HD Graphics 4600", Some(INTEL)),
            adapter(1, "NVIDIA GeForce GTX 850M", Some(NVIDIA)),
        ]);
        assert_eq!(
            reconcile_device_identity(&mut settings, &caps),
            Remap::Unchanged
        );
        assert_eq!(settings.device_id, "directml:1");
    }

    #[test]
    fn automatic_and_other_devices_keep_no_identity() {
        let caps = capabilities(vec![
            cpu(),
            adapter(0, "NVIDIA GeForce GTX 850M", Some(NVIDIA)),
        ]);
        let mut automatic = picked("directml:0", NVIDIA);
        automatic.automatic_device = true;
        reconcile_device_identity(&mut automatic, &caps);
        assert!(automatic.device_identity.is_empty());
        let mut on_cpu = picked("cpu", NVIDIA);
        reconcile_device_identity(&mut on_cpu, &caps);
        assert!(on_cpu.device_identity.is_empty());
        assert_eq!(on_cpu.device_id, "cpu");
    }

    #[test]
    fn two_identical_cards_follow_their_copy_number() {
        let card = "1002:73ff:00000000:c7|AMD Radeon RX 6600";
        let second = format!("{card}#2");
        let mut settings = picked("directml:1", &second);
        let caps = capabilities(vec![
            cpu(),
            adapter(0, "Intel(R) HD Graphics 4600", Some(INTEL)),
            adapter(1, "AMD Radeon RX 6600", Some(card)),
            adapter(2, "AMD Radeon RX 6600", Some(&second)),
        ]);
        assert_eq!(
            reconcile_device_identity(&mut settings, &caps),
            Remap::Moved
        );
        assert_eq!(settings.device_id, "directml:2");
        assert_eq!(identity_name(&second), "AMD Radeon RX 6600");
    }

    #[test]
    fn a_save_from_the_window_keeps_the_identity_and_a_new_pick_records_its_own() {
        let caps = capabilities(vec![
            cpu(),
            adapter(0, "Intel(R) HD Graphics 4600", Some(INTEL)),
            adapter(1, "NVIDIA GeForce GTX 850M", Some(NVIDIA)),
        ]);
        let mut current = picked("directml:1", NVIDIA);
        current.device_pick_lost = "Old card".into();

        // Another setting changed: the window's copy has no identity of its own.
        let mut other_change = picked("directml:1", "");
        carry_device_identity(&current, &mut other_change, &caps);
        assert_eq!(other_change.device_identity, NVIDIA);
        assert_eq!(other_change.device_pick_lost, "Old card");

        // The user picked the Intel adapter: its identity is recorded and the note goes.
        let mut other_pick = picked("directml:0", "");
        carry_device_identity(&current, &mut other_pick, &caps);
        assert_eq!(other_pick.device_identity, INTEL);
        assert!(other_pick.device_pick_lost.is_empty());

        // The user chose Automatic or the CPU: no identity.
        let mut cpu_pick = picked("cpu", "");
        carry_device_identity(&current, &mut cpu_pick, &caps);
        assert!(cpu_pick.device_identity.is_empty());
        assert!(cpu_pick.device_pick_lost.is_empty());
    }
}
