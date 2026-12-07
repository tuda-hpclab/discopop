void scale(double* out, const double* in, int i);  // other.cpp

int main() {
  double in[200];
  double out[200];
  for (int i = 0; i < 200; i++) {
    in[i] = i;
  }
  for (int i = 0; i < 200; i++) {
    // the callee only touches element i: a do-all
    scale(out, in, i);
  }
  return out[3] > 1 ? 0 : 1;
}
