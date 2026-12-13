static unsigned state = 12345u;

unsigned advance() {
  state = state * 1103515245u + 12345u;
  return state >> 8;
}
