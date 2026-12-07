static unsigned state = 12345u;

unsigned draw(unsigned bound) {
  state = state * 1103515245u + 12345u;
  return (state >> 8) % bound;
}
