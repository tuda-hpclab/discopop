unsigned up(int depth);  // main.cpp

static unsigned state = 12345u;

unsigned down(int depth) {
  state = state * 1103515245u + 12345u;
  return (state >> 8) + up(depth);
}
