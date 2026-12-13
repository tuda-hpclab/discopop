unsigned down(int depth);  // other.cpp

// called back by down
unsigned up(int depth) { return depth > 0 ? down(depth - 1) : 1u; }

int main() {
  unsigned drawn[200];
  for (int i = 0; i < 200; i++) {
    // down and up call each other across the files; down advances the state of the generator: not a do-all
    drawn[i] = down(3);
  }
  volatile unsigned used = drawn[3];
  return 0;
}
