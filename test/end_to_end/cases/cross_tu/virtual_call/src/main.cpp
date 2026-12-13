struct Generator {
  virtual unsigned draw(unsigned bound) = 0;
  virtual ~Generator() {}
};

struct Linear : Generator {
  unsigned state = 12345u;
  unsigned draw(unsigned bound) override {
    state = state * 1103515245u + 12345u;
    return (state >> 8) % bound;
  }
};

int main() {
  Generator* generator = new Linear();
  unsigned drawn[200];
  for (int i = 0; i < 200; i++) {
    // a virtual call advancing the state of the generator: not a do-all
    drawn[i] = generator->draw(100);
  }
  delete generator;
  volatile unsigned used = drawn[3];
  return 0;
}
