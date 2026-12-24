// A second thread for the tests of the queues. It calls Cinch as the sound card's
// thread does.

#include <cstdint>
#include <thread>

// Exported by src/test/queues.cinch.
extern "C" {
void test_send_all(int64_t ring, int64_t stop);
void test_write_all(int64_t events, int64_t values);
}

namespace {
std::thread writer;
}

extern "C" {

void start_sending(int64_t ring, int64_t stop) { writer = std::thread(test_send_all, ring, stop); }

void start_writing(int64_t events, int64_t values) { writer = std::thread(test_write_all, events, values); }

void wait_for_writer() { writer.join(); }

} // extern "C"
