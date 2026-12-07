unsigned step();  // step.cpp

int main() {
  unsigned drawn[200];
  for (int i = 0; i < 200; i++) {
    // step calls advance (random.cpp), which carries the state of the generator: not a do-all
    drawn[i] = step();
  }
  volatile unsigned used = drawn[3];
  return 0;
}
