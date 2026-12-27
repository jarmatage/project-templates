---
paths:
  - "cpp/tests/**/*.{cpp,hpp}"
---

# C++ tests

- Start a new `*.test.cpp` rather than letting one grow: clang-tidy takes about
  a minute for a large one, and lints files in parallel.
- Split a slow test with several `SECTION`s, loops or generated values into
  several `TEST_CASE`s. CTest runs each `TEST_CASE` as one process, and only
  different ones side by side.
- A passing `CHECK` or `REQUIRE` is slow too, above all under the sanitizers.
  Don't put one in a loop over much data: count the failures and check the count.
- In helper functions write `CHECK(!x)`, not `CHECK_FALSE(x)`: after a call,
  clang-tidy can report an invalid enumeration inside the latter.
