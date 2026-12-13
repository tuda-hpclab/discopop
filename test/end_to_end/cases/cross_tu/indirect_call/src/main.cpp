static unsigned state = 12345u;

unsigned draw(unsigned bound) {
  state = state * 1103515245u + 12345u;
  return (state >> 8) % bound;
}

int main(int argc, char** argv) {
  unsigned (*generator)(unsigned) = &draw;
  if (argc > 100) {
    generator = nullptr;
  }
  unsigned drawn[200];
  for (int i = 0; i < 200; i++) {
    // an indirect call advancing the state of the generator: not a do-all
    drawn[i] = generator(100);
  }
  volatile unsigned used = drawn[3];
  return 0;
}
