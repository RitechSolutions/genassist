import Foundation
import Testing
@testable import GenassistChatIOS

/// In-memory stand-in for the Keychain. A Swift package's test process has no Keychain
/// entitlement (every call returns errSecMissingEntitlement), so ChatService is tested with this.
final class InMemorySecureStore: SecureValueStore, @unchecked Sendable {
    private let lock = NSLock()
    private var values: [String: Data] = [:]
    /// When true, every write fails, like a Keychain that refuses the item.
    var failWrites = false
    /// When true, nothing can be read, written or deleted, like the Keychain of a device
    /// that has not been unlocked since it restarted (a background launch).
    var locked = false

    func data(forKey key: String) -> Data? {
        lock.withLock { locked ? nil : values[key] }
    }

    @discardableResult func set(_ data: Data, forKey key: String) -> Bool {
        lock.withLock {
            guard !failWrites, !locked else { return false }
            values[key] = data
            return true
        }
    }

    @discardableResult func remove(forKey key: String) -> Bool {
        lock.withLock {
            guard !locked else { return false }
            values[key] = nil
            return true
        }
    }
}

/// Answers the start-conversation call with a fixed new conversation, so tests can start one
/// without a server. Only requests to the tests' own host are answered. A conversation read
/// (GET) answers with `newerMessages`, as the server's messages newer than the saved ones.
final class StubChatAPI: URLProtocol {
    static let host = "chat.example.invalid"
    static let conversationId = "conv-new"
    nonisolated(unsafe) static var newerMessages: [Message] = []
    nonisolated(unsafe) static var conversationReads: [URL] = []

    override class func canInit(with request: URLRequest) -> Bool {
        request.url?.host == host
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        if request.httpMethod == "GET" {
            StubChatAPI.conversationReads.append(request.url!)
            answer(conversationBody())
            return
        }
        let body = """
        {"message":"ok","agent_id":"agent-new","conversation_id":"\(StubChatAPI.conversationId)",\
        "agent_welcome_message":"Hi from the new agent","agent_welcome_title":"New welcome"}
        """
        answer(Data(body.utf8))
    }

    private func answer(_ body: Data) {
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: body)
        client?.urlProtocolDidFinishLoading(self)
    }

    private func conversationBody() -> Data {
        let messages = (try? JSONEncoder().encode(StubChatAPI.newerMessages)).flatMap { String(data: $0, encoding: .utf8) } ?? "[]"
        return Data("""
        {"operator_id":"op","data_source_id":"ds","conversation_date":"2025-10-30T22:00:00Z",\
        "word_count":0,"customer_ratio":0,"agent_ratio":0,"duration":0,"status":"in_progress",\
        "conversation_type":"chat","id":"\(StubChatAPI.conversationId)","created_at":"2025-10-30T22:00:00Z",\
        "updated_at":"2025-10-30T22:00:00Z","messages":\(messages)}
        """.utf8)
    }

    override func stopLoading() {}
}

private let stubChatAPIRegistered: Bool = URLProtocol.registerClass(StubChatAPI.self)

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
        _ = stubChatAPIRegistered
        return ChatService(
            baseURL: "https://\(StubChatAPI.host)",
            apiKey: "test-key",
            metadata: ChatMetadata(userInfo: [:]),
            useWs: false,
            tenant: tenant,
            secureStore: store,
            historyStore: InMemoryProtectedStore()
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

    @Test func aConversationSavedAfterAFailedMoveWinsOnRelaunch() async throws {
        defer { cleanUp() }
        try saveLegacyValues()
        store.failWrites = true
        let service = makeService() // the move fails: the old values stay in UserDefaults
        #expect(defaults.string(forKey: conversationKey) == "conv-legacy")

        store.failWrites = false
        let started = try await service.startConversation()

        #expect(started == StubChatAPI.conversationId)
        #expect(store.data(forKey: conversationKey) == Data(StubChatAPI.conversationId.utf8))
        // No stale copy is left readable in UserDefaults...
        #expect(defaults.object(forKey: conversationKey) == nil)
        #expect(defaults.object(forKey: agentConfigKey) == nil)
        // ...so the relaunch resumes the newest conversation, not the old one.
        let relaunched = makeService()
        #expect(relaunched.getConversationId() == StubChatAPI.conversationId)
        #expect(relaunched.getWelcomeMessage()?.title == "New welcome")
    }

    @Test func retriesTheReinstallCleanUpWhenTheStoreWasLockedOnTheFirstRun() throws {
        defer { cleanUp() }
        store.set(Data("conv-old-install".utf8), forKey: conversationKey)
        store.set(try agentConfigData(), forKey: agentConfigKey)
        store.locked = true // launched in the background before the first unlock

        let first = makeService()

        #expect(first.getConversationId() == nil)
        #expect(defaults.object(forKey: readyKey) == nil, "the clean-up is not marked done")

        store.locked = false
        let second = makeService()

        #expect(second.getConversationId() == nil)
        #expect(second.getWelcomeMessage() == nil)
        #expect(store.data(forKey: conversationKey) == nil)
        #expect(store.data(forKey: agentConfigKey) == nil)
        #expect(defaults.bool(forKey: readyKey))
    }

    @Test func aConversationStartedAfterALockedFirstRunSurvivesTheRelaunch() async throws {
        defer { cleanUp() }
        store.set(Data("conv-old-install".utf8), forKey: conversationKey)
        store.locked = true
        let service = makeService()

        store.locked = false // unlocked while the app is running
        _ = try await service.startConversation()

        // The clean-up ran before the new conversation was saved, so it is kept.
        #expect(makeService().getConversationId() == StubChatAPI.conversationId)
    }

    @Test func ignoresALegacyValueThatIsNotText() {
        defer { cleanUp() }
        // A value removeObject cannot clear: it comes from the registration domain.
        defaults.register(defaults: [conversationKey: 42])

        let service = makeService()

        #expect(service.getConversationId() == nil)
    }
}
