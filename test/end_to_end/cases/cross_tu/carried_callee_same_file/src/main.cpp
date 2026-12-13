// the control of carried_callee: the generator in the file of the loop
static unsigned state = 12345u;

unsigned draw(unsigned bound) {
  state = state * 1103515245u + 12345u;
  return (state >> 8) % bound;
}

int main() {
  unsigned drawn[200];
  for (int i = 0; i < 200; i++) {
    drawn[i] = draw(100);
  }
  volatile unsigned used = drawn[3];
  return 0;
}
