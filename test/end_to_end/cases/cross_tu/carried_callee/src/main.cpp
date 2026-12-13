unsigned draw(unsigned bound);  // random.cpp

int main() {
  unsigned drawn[200];
  for (int i = 0; i < 200; i++) {
    // every call advances the state of the generator: not a do-all
    drawn[i] = draw(100);
  }
  volatile unsigned used = drawn[3];
  return 0;
}
