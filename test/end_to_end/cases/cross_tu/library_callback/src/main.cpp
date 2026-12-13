#include <algorithm>

int main() {
  int values[4] = {1, 2, 3, 4};
  unsigned state = 12345u;
  unsigned drawn[200];
  for (int i = 0; i < 200; i++) {
    // the lambda, called by std::for_each, advances state: not a do-all
    std::for_each(values, values + 4, [&state](int v) { state = state * 1103515245u + v; });
    drawn[i] = state >> 8;
  }
  volatile unsigned used = drawn[3];
  return 0;
}
