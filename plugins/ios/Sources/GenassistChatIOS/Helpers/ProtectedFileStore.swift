import CryptoKit
import Foundation

/// The result of reading a value from a `ProtectedDataStore`.
enum ProtectedRead: Equatable {
    /// Nothing is saved under the key.
    case absent
    case data(Data)
    /// A value is saved but cannot be read now: the device is locked, or has not been
    /// unlocked since it restarted. Try again once it is unlocked.
    case unavailable
}

/// Where the SDK keeps data that is too large or grows too much for the Keychain (the chat
/// history), encrypted on the device.
protocol ProtectedDataStore: Sendable {
    func read(forKey key: String) -> ProtectedRead
    /// Saves `data` under `key`, replacing any value there. Returns false if it was not saved.
    @discardableResult func write(_ data: Data, forKey key: String) -> Bool
    /// Deletes the value saved under `key`. Returns true when nothing is left under it.
    @discardableResult func remove(forKey key: String) -> Bool
}

/// Keeps each value in its own file in the app's Application Support folder.
///
/// The files use complete file protection: they are encrypted with a key that is only
/// available while the device is unlocked. They are excluded from backups, so they never
/// leave this device, and they are deleted with the app. File names are a hash of the key,
/// so the tenant and customer IDs in the key don't show in them.
struct ProtectedFileStore: ProtectedDataStore {
    static let defaultDirectory: URL = {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        return base.appendingPathComponent("GenassistChatIOS", isDirectory: true)
    }()

    let directory: URL

    init(directory: URL = ProtectedFileStore.defaultDirectory) {
        self.directory = directory
    }

    func read(forKey key: String) -> ProtectedRead {
        let url = fileURL(forKey: key)
        guard FileManager.default.fileExists(atPath: url.path) else { return .absent }
        do {
            return .data(try Data(contentsOf: url))
        } catch {
            // The file is there (its name can be seen while the device is locked) but its
            // content is not readable yet.
            GenassistLog.debug("Protected file: read failed (\(GenassistLog.redact(error)))")
            return .unavailable
        }
    }

    @discardableResult
    func write(_ data: Data, forKey key: String) -> Bool {
        do {
            try prepareDirectory()
            try data.write(to: fileURL(forKey: key), options: [.atomic, .completeFileProtection])
            return true
        } catch {
            GenassistLog.debug("Protected file: write failed (\(GenassistLog.redact(error)))")
            return false
        }
    }

    @discardableResult
    func remove(forKey key: String) -> Bool {
        let url = fileURL(forKey: key)
        guard FileManager.default.fileExists(atPath: url.path) else { return true }
        do {
            try FileManager.default.removeItem(at: url)
            return true
        } catch {
            GenassistLog.debug("Protected file: delete failed (\(GenassistLog.redact(error)))")
            return false
        }
    }

    func fileURL(forKey key: String) -> URL {
        let digest = SHA256.hash(data: Data(key.utf8)).map { String(format: "%02x", $0) }.joined()
        return directory.appendingPathComponent("\(digest).json", isDirectory: false)
    }

    /// Creates the folder if needed and keeps it (and so every file in it) out of backups.
    ///
    /// Only the SDK's own folder gets complete protection. `createDirectory` gives its
    /// attributes to every folder it creates, so the folders above it (the app's own
    /// Application Support folder, on a fresh install) are created first, without them:
    /// files the app later puts there would otherwise inherit complete protection and
    /// could not be opened in the background while the device is locked.
    private func prepareDirectory() throws {
        let fileManager = FileManager.default
        try fileManager.createDirectory(
            at: directory.deletingLastPathComponent(),
            withIntermediateDirectories: true,
            attributes: nil
        )
        try fileManager.createDirectory(
            at: directory,
            withIntermediateDirectories: true,
            attributes: [.protectionKey: FileProtectionType.complete]
        )
        var folder = directory
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try folder.setResourceValues(values)
    }
}
