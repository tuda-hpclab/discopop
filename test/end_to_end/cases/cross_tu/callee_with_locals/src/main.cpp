void smooth(double* out, const double* in, int i);  // other.cpp

int main() {
  double in[202];
  double out[200];
  for (int i = 0; i < 202; i++) {
    in[i] = i;
  }
  for (int i = 0; i < 200; i++) {
    // the callee writes and reads locals of its own in every call, but only out[i] is shared: a do-all
    smooth(out, in, i);
  }
  return out[3] > 1 ? 0 : 1;
}
