import Foundation
import Security

/// Where the SDK keeps its sensitive values.
protocol SecureValueStore: Sendable {
    func data(forKey key: String) -> Data?
    @discardableResult func set(_ data: Data, forKey key: String) -> Bool
    @discardableResult func remove(forKey key: String) -> Bool
}

/// Stores the SDK's sensitive values in the Keychain instead of UserDefaults.
///
/// Each value is a generic-password item under one service, keyed by name. Items can be
/// read once the device has been unlocked after a restart, and they never leave this
/// device: a backup restored onto another device does not bring them back.
struct KeychainStore: SecureValueStore {
    /// The service name for the SDK's items in this app. It includes the app's bundle ID, so
    /// two apps that share a Keychain access group never read or overwrite each other's items
    /// (UserDefaults was always per app).
    static let defaultService: String = {
        guard let bundleId = Bundle.main.bundleIdentifier, !bundleId.isEmpty else {
            return "GenassistChatIOS"
        }
        return "GenassistChatIOS.\(bundleId)"
    }()

    let service: String

    init(service: String = KeychainStore.defaultService) {
        self.service = service
    }

    /// The value saved under `key`, or nil when there is none or the Keychain cannot be read.
    func data(forKey key: String) -> Data? {
        var query = baseQuery(forKey: key)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne

        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        guard status == errSecSuccess else {
            if status != errSecItemNotFound {
                GenassistLog.debug("Keychain: read failed (status \(status))")
            }
            return nil
        }
        return result as? Data
    }

    /// Saves `data` under `key`, replacing any value already there. Returns false if the
    /// Keychain refused it.
    @discardableResult
    func set(_ data: Data, forKey key: String) -> Bool {
        let query = baseQuery(forKey: key)
        let attributes: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]

        var status = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            let item = query.merging(attributes) { _, new in new }
            status = SecItemAdd(item as CFDictionary, nil)
        }
        guard status == errSecSuccess else {
            GenassistLog.debug("Keychain: write failed (status \(status))")
            return false
        }
        return true
    }

    /// Deletes the value saved under `key`. Returns true when nothing is left under it.
    @discardableResult
    func remove(forKey key: String) -> Bool {
        let status = SecItemDelete(baseQuery(forKey: key) as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            GenassistLog.debug("Keychain: delete failed (status \(status))")
            return false
        }
        return true
    }

    private func baseQuery(forKey key: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key,
            kSecUseDataProtectionKeychain as String: true,
        ]
    }
}
