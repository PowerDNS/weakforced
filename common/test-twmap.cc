#define BOOST_TEST_DYN_LINK
#define BOOST_TEST_NO_MAIN
#ifdef HAVE_CONFIG_H
#include "config.h"
#endif

#include <boost/test/unit_test.hpp>
#include <chrono>
#include <thread>
#include <vector>
#include "twmap.hh"

BOOST_AUTO_TEST_SUITE(test_twmap)

  // A key written all the time must count exactly the writes of the last num_windows
  // windows, also after the ring has wrapped. Writing starts in the middle of a window,
  // so the key's cleaning isn't aligned to the window boundaries.
  BOOST_AUTO_TEST_CASE(test_busy_key_windows)
  {
    const int window_size = 2, num_windows = 2;
    // create the DB just after a second boundary, so its start time is known
    std::time_t t = time(nullptr);
    while (time(nullptr) == t)
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    TWStatsDB<std::string> db("test_busy_key", window_size, num_windows);
    std::time_t start = time(nullptr);
    FieldMap fm;
    fm["count"] = "int";
    db.setFields(fm);
    while (time(nullptr) < start + 1)
      std::this_thread::sleep_for(std::chrono::milliseconds(5));

    // more than two full rings
    std::vector<std::time_t> writes;
    auto end = std::chrono::steady_clock::now() + std::chrono::seconds(2 * window_size * num_windows + 1);
    int checks = 0;
    while (std::chrono::steady_clock::now() < end) {
      std::time_t before = time(nullptr);
      db.add("key", "count", 1);
      int got = db.get("key", "count");
      std::time_t after = time(nullptr);
      writes.push_back(before);
      // the DB reads the clock itself: only check when all of this was in one second
      if (before == after) {
        long cur_window = (before - start) / window_size;
        int expected = 0;
        for (auto w : writes)
          if ((w - start) / window_size > cur_window - num_windows)
            expected++;
        BOOST_CHECK_EQUAL(got, expected);
        checks++;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    BOOST_CHECK_GT(checks, 50);
  }

BOOST_AUTO_TEST_SUITE_END();
