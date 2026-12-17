//! Éjection sécurisée des disques USB et cartes mémoire sous Windows (API Win32 typée via windows-sys).

const EJECTABLE_BUSES: &[&str] = &["USB", "USBSTOR", "UASPSTOR", "SD", "SDBUS", "USB4"];

fn drive_letter(root: &str) -> Option<String> {
    let cleaned = root.trim_end_matches(['\\', '/']);
    let bytes = cleaned.as_bytes();
    if bytes.len() == 2 && bytes[1] == b':' && bytes[0].is_ascii_alphabetic() {
        Some(cleaned.to_uppercase())
    } else {
        None
    }
}

#[cfg(windows)]
mod win {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use std::ptr::{null, null_mut};
    use std::thread;
    use std::time::Duration;

    use windows_sys::core::GUID;
    use windows_sys::Win32::Devices::DeviceAndDriverInstallation::{
        CM_Get_Device_IDW, CM_Get_Parent, CM_Request_Device_EjectW, SetupDiDestroyDeviceInfoList,
        SetupDiEnumDeviceInterfaces, SetupDiGetClassDevsW, SetupDiGetDeviceInterfaceDetailW,
        DIGCF_DEVICEINTERFACE, DIGCF_PRESENT, SP_DEVICE_INTERFACE_DATA,
        SP_DEVICE_INTERFACE_DETAIL_DATA_W, SP_DEVINFO_DATA,
    };
    use windows_sys::Win32::Foundation::{CloseHandle, INVALID_HANDLE_VALUE};
    use windows_sys::Win32::Storage::FileSystem::{
        CreateFileW, FILE_SHARE_READ, FILE_SHARE_WRITE, OPEN_EXISTING,
    };
    use windows_sys::Win32::System::Ioctl::{
        IOCTL_STORAGE_GET_DEVICE_NUMBER, STORAGE_DEVICE_NUMBER,
    };
    use windows_sys::Win32::System::IO::DeviceIoControl;

    use super::{drive_letter, EJECTABLE_BUSES};

    const GUID_DEVINTERFACE_DISK: GUID = GUID {
        data1: 0x53F56307,
        data2: 0xB6BF,
        data3: 0x11D0,
        data4: [0x94, 0xF2, 0x00, 0xA0, 0xC9, 0x1E, 0xFB, 0x8B],
    };

    fn to_wide(s: &str) -> Vec<u16> {
        OsStr::new(s).encode_wide().chain(Some(0)).collect()
    }

    fn device_number(path: &str) -> Option<(u32, u32)> {
        let wide = to_wide(path);
        let handle = unsafe {
            CreateFileW(
                wide.as_ptr(),
                0,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                null(),
                OPEN_EXISTING,
                0,
                null_mut(),
            )
        };
        if handle == INVALID_HANDLE_VALUE || handle.is_null() {
            return None;
        }
        let mut sdn: STORAGE_DEVICE_NUMBER = unsafe { std::mem::zeroed() };
        let mut returned = 0u32;
        let ok = unsafe {
            DeviceIoControl(
                handle,
                IOCTL_STORAGE_GET_DEVICE_NUMBER,
                null(),
                0,
                &mut sdn as *mut _ as *mut _,
                std::mem::size_of::<STORAGE_DEVICE_NUMBER>() as u32,
                &mut returned,
                null_mut(),
            )
        };
        unsafe { CloseHandle(handle) };
        if ok != 0 {
            Some((sdn.DeviceType, sdn.DeviceNumber))
        } else {
            None
        }
    }

    fn disk_devinst(wanted: (u32, u32)) -> Option<u32> {
        let devs = unsafe {
            SetupDiGetClassDevsW(
                &GUID_DEVINTERFACE_DISK,
                null(),
                null_mut(),
                DIGCF_PRESENT | DIGCF_DEVICEINTERFACE,
            )
        };
        if devs == INVALID_HANDLE_VALUE as isize || devs == 0 {
            return None;
        }
        let mut found = None;
        let mut index = 0u32;
        loop {
            let mut iface: SP_DEVICE_INTERFACE_DATA = unsafe { std::mem::zeroed() };
            iface.cbSize = std::mem::size_of::<SP_DEVICE_INTERFACE_DATA>() as u32;
            let ok = unsafe {
                SetupDiEnumDeviceInterfaces(
                    devs,
                    null(),
                    &GUID_DEVINTERFACE_DISK,
                    index,
                    &mut iface,
                )
            };
            if ok == 0 {
                break;
            }
            index += 1;

            let mut required = 0u32;
            unsafe {
                SetupDiGetDeviceInterfaceDetailW(
                    devs,
                    &iface,
                    null_mut(),
                    0,
                    &mut required,
                    null_mut(),
                );
            }
            let detail_header = std::mem::size_of::<SP_DEVICE_INTERFACE_DETAIL_DATA_W>() as u32;
            if required < detail_header {
                continue;
            }
            let mut buf = vec![0u8; required as usize];
            let detail_ptr = buf.as_mut_ptr() as *mut SP_DEVICE_INTERFACE_DETAIL_DATA_W;
            unsafe {
                (*detail_ptr).cbSize = detail_header;
            }
            let mut info: SP_DEVINFO_DATA = unsafe { std::mem::zeroed() };
            info.cbSize = std::mem::size_of::<SP_DEVINFO_DATA>() as u32;
            let ok = unsafe {
                SetupDiGetDeviceInterfaceDetailW(
                    devs,
                    &iface,
                    detail_ptr,
                    required,
                    null_mut(),
                    &mut info,
                )
            };
            if ok == 0 {
                continue;
            }
            let path_ptr = unsafe { (*detail_ptr).DevicePath.as_ptr() };
            let mut len = 0usize;
            unsafe {
                while *path_ptr.add(len) != 0 {
                    len += 1;
                }
            }
            let slice = unsafe { std::slice::from_raw_parts(path_ptr, len) };
            let dev_path = String::from_utf16_lossy(slice);
            if device_number(&dev_path) == Some(wanted) {
                found = Some(info.DevInst);
                break;
            }
        }
        unsafe {
            SetupDiDestroyDeviceInfoList(devs);
        }
        found
    }

    fn device_id_str(devinst: u32) -> String {
        let mut buf = [0u16; 400];
        let res = unsafe { CM_Get_Device_IDW(devinst, buf.as_mut_ptr(), buf.len() as u32, 0) };
        if res != 0 {
            return String::new();
        }
        let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
        String::from_utf16_lossy(&buf[..len])
    }

    fn find_ejectable(root: &str) -> Option<u32> {
        let drive = drive_letter(root)?;
        let num = device_number(&format!(r"\\.\{drive}"))?;
        let disk = disk_devinst(num)?;
        let mut parent = 0u32;
        if unsafe { CM_Get_Parent(&mut parent, disk, 0) } != 0 {
            return None;
        }
        Some(parent)
    }

    pub fn can_eject(root: &str) -> bool {
        let Some(drive) = drive_letter(root) else {
            return false;
        };
        let sys = std::env::var("SystemDrive")
            .unwrap_or_else(|_| "C:".to_string())
            .to_uppercase();
        if drive == sys {
            return false;
        }
        let Some(devinst) = find_ejectable(root) else {
            return false;
        };
        let id = device_id_str(devinst).to_uppercase();
        EJECTABLE_BUSES.iter().any(|bus| id.starts_with(bus))
    }

    pub fn eject(root: &str) -> Option<String> {
        if !can_eject(root) {
            return Some(
                "Ce lecteur n'est pas un disque USB ou une carte mémoire : disKdenc ne l'éjecte pas."
                    .to_string(),
            );
        }
        let devinst = find_ejectable(root)?;
        let mut last_veto = String::new();
        for attempt in 0..5 {
            if attempt > 0 {
                thread::sleep(Duration::from_secs(1));
            }
            let mut veto_type = 0i32;
            let mut veto_buf = [0u16; 260];
            let res = unsafe {
                CM_Request_Device_EjectW(
                    devinst,
                    &mut veto_type,
                    veto_buf.as_mut_ptr(),
                    veto_buf.len() as u32,
                    0,
                )
            };
            if res == 0 && veto_type == 0 {
                return None;
            }
            let len = veto_buf.iter().position(|&c| c == 0).unwrap_or(veto_buf.len());
            last_veto = String::from_utf16_lossy(&veto_buf[..len]).trim().to_string();
        }
        let detail = if last_veto.is_empty() {
            String::new()
        } else {
            format!(" ({last_veto})")
        };
        Some(format!(
            "Un logiciel utilise encore le disque{detail} (une fenêtre de l'Explorateur, un fichier ouvert…). Ferme-le puis réessaie."
        ))
    }
}

#[cfg(target_os = "linux")]
mod linux {
    use std::fs;
    use std::path::Path;
    use std::process::Command;

    use crate::device::linux_device_for_mount;

    fn block_device(root: &str) -> Option<String> {
        let dev = linux_device_for_mount(Path::new(root))?;
        if !dev.starts_with("/dev/") {
            return None;
        }
        fs::canonicalize(&dev)
            .ok()
            .map(|p| p.to_string_lossy().into_owned())
    }

    fn parent_disk(block_dev: &str) -> Option<String> {
        let name = Path::new(block_dev).file_name()?.to_string_lossy().into_owned();
        let sys_class = Path::new("/sys/class/block").join(&name);
        if sys_class.join("partition").exists() {
            if let Ok(resolved) = fs::canonicalize(&sys_class) {
                if let Some(parent_name) = resolved.parent().and_then(|p| p.file_name()) {
                    let pname = parent_name.to_string_lossy().into_owned();
                    if Path::new("/sys/block").join(&pname).exists() {
                        return Some(pname);
                    }
                }
            }
        }
        if Path::new("/sys/block").join(&name).exists() {
            return Some(name);
        }
        None
    }

    pub fn can_eject(root: &str) -> bool {
        let trimmed = root.trim_end_matches('/');
        if !(trimmed.starts_with("/media/")
            || trimmed.starts_with("/run/media/")
            || trimmed.starts_with("/mnt/"))
        {
            return false;
        }
        let Some(dev) = block_device(trimmed) else {
            return false;
        };
        let Some(disk) = parent_disk(&dev) else {
            return false;
        };
        let sys_block = Path::new("/sys/block").join(&disk);
        if let Ok(val) = fs::read_to_string(sys_block.join("removable")) {
            if val.trim() == "1" {
                return true;
            }
        }
        if let Ok(real) = fs::canonicalize(&sys_block) {
            let s = real.to_string_lossy();
            if s.contains("/usb") || s.contains("/mmc") {
                return true;
            }
        }
        false
    }

    pub fn eject(root: &str) -> Option<String> {
        if !can_eject(root) {
            return Some(
                "Ce lecteur n'est pas un disque USB ou une carte mémoire : disKdenc ne l'éjecte pas."
                    .to_string(),
            );
        }
        let Some(dev) = block_device(root) else {
            return Some("Impossible de retrouver le périphérique correspondant.".to_string());
        };
        let parent = parent_disk(&dev);
        if let Ok(output) = Command::new("udisksctl")
            .args(["unmount", "-b", &dev])
            .output()
        {
            if !output.status.success() {
                let err = String::from_utf8_lossy(&output.stderr).trim().to_string();
                let msg = if err.is_empty() {
                    String::from_utf8_lossy(&output.stdout).trim().to_string()
                } else {
                    err
                };
                if msg.to_lowercase().contains("busy") {
                    return Some(
                        "Un logiciel utilise encore ce support (gestionnaire de fichiers, fichier ouvert…). Ferme-le puis réessaie."
                            .to_string(),
                    );
                }
                return Some(format!("Impossible de démonter le support : {msg}"));
            }
            if let Some(disk) = parent {
                let _ = Command::new("udisksctl")
                    .args(["power-off", "-b", &format!("/dev/{disk}")])
                    .output();
            }
            return None;
        }
        if let Ok(output) = Command::new("gio").args(["mount", "-u", root]).output() {
            if output.status.success() {
                return None;
            }
            let err = String::from_utf8_lossy(&output.stderr).trim().to_string();
            return Some(format!("Impossible de démonter le support : {err}"));
        }
        match Command::new("umount").arg(root).output() {
            Ok(out) if out.status.success() => None,
            Ok(out) => Some(format!(
                "Impossible de démonter le support : {}",
                String::from_utf8_lossy(&out.stderr).trim()
            )),
            Err(e) => Some(format!("Impossible de démonter le support : {e}")),
        }
    }
}

pub fn can_eject(root: &str) -> bool {
    #[cfg(windows)]
    {
        win::can_eject(root)
    }
    #[cfg(target_os = "linux")]
    {
        let _ = (EJECTABLE_BUSES, drive_letter(root));
        linux::can_eject(root)
    }
    #[cfg(not(any(windows, target_os = "linux")))]
    {
        let _ = (root, EJECTABLE_BUSES, drive_letter(root));
        false
    }
}

pub fn eject(root: &str) -> Option<String> {
    #[cfg(windows)]
    {
        win::eject(root)
    }
    #[cfg(target_os = "linux")]
    {
        linux::eject(root)
    }
    #[cfg(not(any(windows, target_os = "linux")))]
    {
        let _ = root;
        Some("L'éjection n'est pas disponible sur ce système.".to_string())
    }
}
