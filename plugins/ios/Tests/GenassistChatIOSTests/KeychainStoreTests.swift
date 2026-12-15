import Foundation
import Testing
@testable import GenassistChatIOS

/// True when this test process may use the Keychain. A bare `swift test` / `xcodebuild test`
/// run of a package has no host app, so the simulator refuses Keychain calls
/// (errSecMissingEntitlement); these tests then skip instead of failing.
private let keychainIsAvailable: Bool = {
    let probe = KeychainStore(service: "GenassistChatIOSTests.probe")
    defer { probe.remove(forKey: "probe") }
    return probe.set(Data("probe".utf8), forKey: "probe")
}()

@Suite(.serialized, .enabled(if: keychainIsAvailable, "This test process has no Keychain access"))
struct KeychainStoreTests {
    /// A service name of its own per test, so tests never touch the SDK's real items.
    let store = KeychainStore(service: "GenassistChatIOSTests.\(UUID().uuidString)")
    let key = "genassist_agent_config_test"

    @Test func returnsNilWhenNothingIsSaved() {
        #expect(store.data(forKey: key) == nil)
    }

    @Test func savesAndReadsBackData() {
        defer { store.remove(forKey: key) }
        let data = Data("{\"agentId\":\"a1\"}".utf8)
        #expect(store.set(data, forKey: key))
        #expect(store.data(forKey: key) == data)
    }

    @Test func replacesAnEarlierValue() {
        defer { store.remove(forKey: key) }
        store.set(Data("first".utf8), forKey: key)
        store.set(Data("second".utf8), forKey: key)
        #expect(store.data(forKey: key) == Data("second".utf8))
    }

    @Test func removeDeletesTheValue() {
        store.set(Data("value".utf8), forKey: key)
        #expect(store.remove(forKey: key))
        #expect(store.data(forKey: key) == nil)
        #expect(store.remove(forKey: key), "removing a missing value still succeeds")
    }

    @Test func keysAreKeptApart() {
        defer {
            store.remove(forKey: "a")
            store.remove(forKey: "b")
        }
        store.set(Data("A".utf8), forKey: "a")
        store.set(Data("B".utf8), forKey: "b")
        #expect(store.data(forKey: "a") == Data("A".utf8))
        #expect(store.data(forKey: "b") == Data("B".utf8))
    }
}
