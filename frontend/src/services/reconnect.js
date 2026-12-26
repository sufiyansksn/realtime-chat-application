// How long to wait before the next reconnect attempt.
//
// A fixed pause hammers a server that is down, and every browser retries in
// lock-step the moment it comes back. This doubles the wait after each failure
// (1s, 2s, 4s ... up to 30s) and adds randomness so users do not all retry at
// the same instant.

export function createBackoff({
    baseMs = 1000,
    maxMs = 30000,
    random = Math.random,
} = {}) {
    let attempt = 0;

    return {
        nextDelay() {
            const ceiling = Math.min(maxMs, baseMs * 2 ** attempt);
            attempt += 1;

            // somewhere between half the ceiling and the ceiling
            return Math.round(ceiling / 2 + random() * (ceiling / 2));
        },

        // call after a successful connection
        reset() {
            attempt = 0;
        },
    };
}