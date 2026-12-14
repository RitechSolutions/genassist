import Foundation
import Security

/// Stores small pieces of data in the Keychain as generic passwords, one item per key.
///
/// Use it instead of `UserDefaults` for anything that should not sit unencrypted on the device.
/// Items are readable after the first unlock and stay on this device (they are not synced
/// or restored to another device from a backup).
struct KeychainStore {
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

    /// Returns the data saved for `key`, or nil if there is none.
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

    /// Saves `data` for `key`, replacing any earlier value. Returns false if the Keychain refused it.
    @discardableResult
    func set(_ data: Data, forKey key: String) -> Bool {
        let query = baseQuery(forKey: key)
        let attributes: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]

        var status = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            var addQuery = query
            addQuery.merge(attributes) { _, new in new }
            status = SecItemAdd(addQuery as CFDictionary, nil)
        }
        if status != errSecSuccess {
            GenassistLog.debug("Keychain: write failed (status \(status))")
            return false
        }
        return true
    }

    /// Deletes the value saved for `key`, if any.
    func removeValue(forKey key: String) {
        let status = SecItemDelete(baseQuery(forKey: key) as CFDictionary)
        if status != errSecSuccess && status != errSecItemNotFound {
            GenassistLog.debug("Keychain: delete failed (status \(status))")
        }
    }

    private func baseQuery(forKey key: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key,
        ]
    }
}
