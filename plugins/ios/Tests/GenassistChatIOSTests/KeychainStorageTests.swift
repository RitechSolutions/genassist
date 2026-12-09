import Foundation
import Security
import Testing
@testable import GenassistChatIOS

/// In-memory stand-in for the Keychain. A Swift package's test process has no Keychain
/// entitlement (every call returns errSecMissingEntitlement), so ChatService is tested with this.
final class InMemorySecureStore: SecureValueStore, @unchecked Sendable {
    private let lock = NSLock()
    private var values: [String: Data] = [:]
    /// When true, every write fails, like a Keychain that refuses the item.
    var failWrites = false

    func data(forKey key: String) -> Data? {
        lock.withLock { values[key] }
    }

    @discardableResult func set(_ data: Data, forKey key: String) -> Bool {
        lock.withLock {
            guard !failWrites else { return false }
            values[key] = data
            return true
        }
    }

    @discardableResult func remove(forKey key: String) -> Bool {
        lock.withLock { values[key] = nil }
        return true
    }
}

/// Whether this test process may use the Keychain (an app-hosted run can; a plain package run cannot).
private let keychainAvailable: Bool = {
    let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "GenassistChatIOSTests.probe",
        kSecAttrAccount as String: "probe",
    ]
    return SecItemDelete(query as CFDictionary) != errSecMissingEntitlement
}()

@Suite struct KeychainStoreTests {
    @Test(.enabled(if: keychainAvailable, "needs a test host with Keychain access"))
    func savesReplacesAndRemovesAValue() {
        let store = KeychainStore(service: "GenassistChatIOSTests.\(UUID().uuidString)")
        let key = "value"
        #expect(store.data(forKey: key) == nil)

        #expect(store.set(Data("first".utf8), forKey: key))
        #expect(store.data(forKey: key) == Data("first".utf8))

        #expect(store.set(Data("second".utf8), forKey: key))
        #expect(store.data(forKey: key) == Data("second".utf8))

        #expect(store.remove(forKey: key))
        #expect(store.data(forKey: key) == nil)
        #expect(store.remove(forKey: key), "removing a missing value still succeeds")
    }
}

/// ChatService keeps the conversation ID and the agent configuration in the secure store.
/// Each test uses its own tenant, so its UserDefaults keys are its own.
@MainActor
@Suite struct ChatServiceSecureStorageTests {
    let tenant = "tests-\(UUID().uuidString)"
    let store = InMemorySecureStore()
    let defaults = UserDefaults.standard

    var conversationKey: String { "genassist_conversation_id_tenant_\(tenant)" }
    var agentConfigKey: String { "genassist_agent_config_tenant_\(tenant)" }
    var readyKey: String { "genassist_secure_store_ready_tenant_\(tenant)" }

    func makeService() -> ChatService {
        ChatService(
            baseURL: "https://chat.example.invalid",
            apiKey: "test-key",
            metadata: ChatMetadata(userInfo: [:]),
            useWs: false,
            tenant: tenant,
            secureStore: store
        )
    }

    func agentConfigData() throws -> Data {
        try JSONEncoder().encode(AgentConfiguration(
            agentId: "agent-1",
            conversationId: "conv-legacy",
            agentWelcomeMessage: "Hi there",
            agentWelcomeTitle: "Welcome",
            agentWelcomeImage: nil,
            agentPossibleQueries: ["Track my order"],
            agentThinkingPhrases: nil
        ))
    }

    /// What an older SDK version left behind in UserDefaults.
    func saveLegacyValues() throws {
        defaults.set("conv-legacy", forKey: conversationKey)
        defaults.set(try agentConfigData(), forKey: agentConfigKey)
    }

    func cleanUp() {
        for key in [conversationKey, agentConfigKey, readyKey] {
            defaults.removeObject(forKey: key)
        }
    }

    @Test func movesValuesSavedByAnOlderSdkOutOfUserDefaults() throws {
        defer { cleanUp() }
        try saveLegacyValues()

        let service = makeService()

        // The chat still works with the moved values...
        #expect(service.getConversationId() == "conv-legacy")
        #expect(service.getWelcomeMessage()?.description == "Hi there")
        #expect(service.getPossibleQueries() == ["Track my order"])
        // ...they are now in the secure store...
        #expect(store.data(forKey: conversationKey) == Data("conv-legacy".utf8))
        let storedConfig = try #require(store.data(forKey: agentConfigKey))
        let decodedConfig = try JSONDecoder().decode(AgentConfiguration.self, from: storedConfig)
        #expect(decodedConfig.agentId == "agent-1")
        #expect(decodedConfig.agentWelcomeMessage == "Hi there")
        // ...and gone from UserDefaults.
        #expect(defaults.object(forKey: conversationKey) == nil)
        #expect(defaults.object(forKey: agentConfigKey) == nil)
    }

    @Test func nextLaunchReadsTheValuesFromTheSecureStore() throws {
        defer { cleanUp() }
        try saveLegacyValues()
        _ = makeService() // first launch moves them

        let relaunched = makeService()

        #expect(relaunched.getConversationId() == "conv-legacy")
        #expect(relaunched.getWelcomeMessage()?.title == "Welcome")
        #expect(defaults.object(forKey: conversationKey) == nil)
        #expect(defaults.object(forKey: agentConfigKey) == nil)
    }

    @Test func keepsWorkingAndRetriesWhenTheSecureStoreRefusesTheMove() throws {
        defer { cleanUp() }
        try saveLegacyValues()
        store.failWrites = true

        let service = makeService()

        // Nothing is lost: the chat uses the old values and they stay put for a retry.
        #expect(service.getConversationId() == "conv-legacy")
        #expect(service.getWelcomeMessage()?.description == "Hi there")
        #expect(defaults.string(forKey: conversationKey) == "conv-legacy")

        store.failWrites = false
        let relaunched = makeService()

        #expect(relaunched.getConversationId() == "conv-legacy")
        #expect(store.data(forKey: conversationKey) == Data("conv-legacy".utf8))
        #expect(defaults.object(forKey: conversationKey) == nil)
        #expect(defaults.object(forKey: agentConfigKey) == nil)
    }

    @Test func dropsValuesLeftFromAnEarlierInstall() throws {
        defer { cleanUp() }
        // The app was deleted and installed again: the Keychain kept its items,
        // UserDefaults (and so the ready flag) did not.
        store.set(Data("conv-old-install".utf8), forKey: conversationKey)
        store.set(try agentConfigData(), forKey: agentConfigKey)

        let service = makeService()

        #expect(service.getConversationId() == nil)
        #expect(service.getWelcomeMessage() == nil)
        #expect(store.data(forKey: conversationKey) == nil)
        #expect(store.data(forKey: agentConfigKey) == nil)
    }

    @Test func resetRemovesTheValuesFromTheSecureStore() throws {
        defer { cleanUp() }
        try saveLegacyValues()
        let service = makeService()
        #expect(store.data(forKey: conversationKey) != nil)

        service.resetConversation()

        #expect(service.getConversationId() == nil)
        #expect(store.data(forKey: conversationKey) == nil)
        #expect(store.data(forKey: agentConfigKey) == nil)
        #expect(makeService().getConversationId() == nil)
    }
}
