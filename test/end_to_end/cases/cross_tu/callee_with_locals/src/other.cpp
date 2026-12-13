// locals of the callee: every call writes them before reading them, so the calls of different iterations do not
// depend on each other, although they reuse the same stack slots
static double weight(double x) {
  double w = x * 0.5;
  w = w + 1.0;
  return w;
}

void smooth(double* out, const double* in, int i) {
  double window[3];
  window[0] = in[i];
  window[1] = in[i + 1];
  window[2] = in[i + 2];
  double sum = window[0] + window[1] + window[2];
  double scaled = sum / weight(window[1]);
  out[i] = scaled;
}
