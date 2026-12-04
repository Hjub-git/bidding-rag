package com.bidding.config;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.test.util.ReflectionTestUtils;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class RagClientConfigTest {

    private RagClientConfig buildConfig(String rawBaseUrl, String token) {
        RagClientConfig config = new RagClientConfig();
        ReflectionTestUtils.setField(config, "rawPythonBaseUrl", rawBaseUrl);
        ReflectionTestUtils.setField(config, "internalToken", token);
        return config;
    }

    @Test
    void rejectsNullToken() {
        RagClientConfig config = buildConfig("http://rag-service:8000", null);
        assertThrows(IllegalStateException.class, config::validateAndNormalize);
    }

    @ParameterizedTest
    @ValueSource(strings = {
            "",
            "   ",
            "short-15-chars!",
            "rag-internal-dev-token-2026"
    })
    void rejectsBlankShortOrLegacyDefaultToken(String badToken) {
        RagClientConfig config = buildConfig("http://rag-service:8000", badToken);
        assertThrows(IllegalStateException.class, config::validateAndNormalize);
    }

    @Test
    void acceptsValidTokenAndStripsTrailingSlashes() {
        String validToken = "prod-strong-internal-token-2026-xyz";
        RagClientConfig config = buildConfig("  http://rag-service:8000///  ", validToken);

        config.validateAndNormalize();

        assertEquals("http://rag-service:8000", config.getPythonBaseUrl());
        assertEquals(validToken, config.getInternalToken());
    }

    @Test
    void createsIsolatedExecutorsForSseProxyIngestAndHeavyTasks() {
        RagClientConfig config = new RagClientConfig();
        ThreadPoolTaskExecutor proxyExec = config.ragProxyExecutor();
        ThreadPoolTaskExecutor ingestExec = config.ragIngestExecutor();
        ThreadPoolTaskExecutor taskExec = config.biddingTaskExecutor();
        try {
            assertEquals("rag-proxy-", proxyExec.getThreadNamePrefix());
            assertEquals("rag-ingest-", ingestExec.getThreadNamePrefix());
            assertEquals("bidding-task-", taskExec.getThreadNamePrefix());
            assertNotEquals(proxyExec.getThreadNamePrefix(), taskExec.getThreadNamePrefix());
        } finally {
            proxyExec.shutdown();
            ingestExec.shutdown();
            taskExec.shutdown();
        }
    }
}
