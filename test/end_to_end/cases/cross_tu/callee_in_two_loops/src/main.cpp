void add(double* dst, const double* src, int i);  // other.cpp

int main() {
  double x[201];
  double y[200];
  double z[200];
  for (int i = 0; i < 200; i++) {
    x[i] = i;
    y[i] = 0;
    z[i] = i;
  }
  x[200] = 0;
  for (int i = 0; i < 200; i++) {
    // x[i + 1] += x[i]: carried, not a do-all
    add(x + 1, x, i);
  }
  for (int i = 0; i < 200; i++) {
    // y[i] += z[i]: a do-all, although it calls the same function
    add(y, z, i);
  }
  volatile double used = x[3] + y[3];
  return used < 0 ? 1 : 0;
}
