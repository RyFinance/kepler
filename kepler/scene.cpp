// Software perspective renderer. Units are normalized by the camera's view radius.
// Camera axes are right, up, forward. Positive z is distance from the eye.
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <algorithm>
#include <cmath>
#include <cstring>
#include <vector>
using namespace std;

namespace {
struct Vec {
    double x, y, z;
    Vec operator+(Vec b) const { return {x + b.x, y + b.y, z + b.z}; }
    Vec operator-(Vec b) const { return {x - b.x, y - b.y, z - b.z}; }
    Vec operator*(double k) const { return {x * k, y * k, z * k}; }
    double dot(Vec b) const { return x * b.x + y * b.y + z * b.z; }
    double norm() const { return sqrt(dot(*this)); }
    Vec unit() const { return *this * (1. / max(1e-15, norm())); }
};
Vec vec(const double *v) { return {v[0], v[1], v[2]}; }
double sat(double s) { return clamp(s, 0., 1.); }
unsigned char channel(double x) { return (unsigned char)clamp(x, 0., 255.); }
constexpr double nearZ = .025, pi = 3.141592653589793;
struct Scene {
    int w, h;
    double f;
    unsigned char *pixels;
    const unsigned char *land;
    vector<float> depth;
    Scene(int W, int H, double F, unsigned char *out, const unsigned char *map)
        : w(W), h(H), f(F), pixels(out), land(map), depth(W * H, 1.e20f) {
        for (int i = 0; i < w * h; i++)
            paint(i, {5, 9, 16});
    }
    void paint(int i, Vec c) {
        auto p = pixels + 4 * i;
        p[0] = channel(c.x);
        p[1] = channel(c.y);
        p[2] = channel(c.z);
        p[3] = 255;
    }
    Vec color(int i) const {
        auto p = pixels + 4 * i;
        return {double(p[0]), double(p[1]), double(p[2])};
    }
    // Points represent catalogue sources or quadrature samples of emitting volumes.
    void splat(const double *row) {
        Vec a = vec(row), c = vec(row + 3);
        if (a.z < nearZ)
            return;
        double u = w * .5 + f * a.x / a.z - .5, v = h * .5 - f * a.y / a.z - .5;
        double r = clamp(row[6], .75, 8.);
        if (!(u >= -r && u < w + r && v >= -r && v < h + r))
            return;
        for (int y = max(0, int(v - r)); y <= min(h - 1, int(v + r)); y++)
            for (int x = max(0, int(u - r)); x <= min(w - 1, int(u + r)); x++) {
                double t = 1 - ((x - u) * (x - u) + (y - v) * (y - v)) / (r * r);
                if (t <= 0)
                    continue;
                int i = y * w + x;
                Vec base = color(i);
                // Soft saturation keeps the projected central bulge legible edge-on.
                paint(i,
                      base + Vec{(255 - base.x) * c.x, (255 - base.y) * c.y, (255 - base.z) * c.z} *
                                 (t * t / 255.));
            }
    }
    void segment(const double *row) {
        Vec a = vec(row), b = vec(row + 3), c = vec(row + 6);
        if (a.z < nearZ && b.z < nearZ)
            return;
        if (a.z < nearZ)
            a = a + (b - a) * ((nearZ - a.z) / (b.z - a.z));
        if (b.z < nearZ)
            b = b + (a - b) * ((nearZ - b.z) / (a.z - b.z));
        double x0 = w * .5 + f * a.x / a.z - .5, y0 = h * .5 - f * a.y / a.z - .5;
        double dx = w * .5 + f * b.x / b.z - .5 - x0, dy = h * .5 - f * b.y / b.z - .5 - y0;
        double l2 = dx * dx + dy * dy;
        if (l2 < 1.e-7)
            return;
        int left = int(clamp(min(x0, x0 + dx) - 1.5, 0., double(w)));
        int right = int(clamp(max(x0, x0 + dx) + 1.5, -1., double(w - 1)));
        int top = int(clamp(min(y0, y0 + dy) - 1.5, 0., double(h)));
        int bottom = int(clamp(max(y0, y0 + dy) + 1.5, -1., double(h - 1)));
        for (int y = top; y <= bottom; y++)
            for (int x = left; x <= right; x++) {
                double t = sat(((x - x0) * dx + (y - y0) * dy) / l2);
                double X = x - x0 - dx * t, Y = y - y0 - dy * t;
                double d = X * X + Y * Y;
                if (d > 1.6)
                    continue;
                int i = y * w + x;
                double z = 1. / ((1 - t) / a.z + t / b.z);
                if (depth[i] < z)
                    continue;
                double alpha = sat(1.16 - sqrt(d)) * sat(2.25 / z);
                paint(i, color(i) * (1 - alpha) + c * alpha);
                if (alpha > .4)
                    depth[i] = z;
            }
    }
    // Analytic sphere hit, plus a ray-plane intersection with Saturn's annulus.
    void body(const double *row) {
        Vec center = vec(row), base = vec(row + 5), light = vec(row + 8);
        double R = row[3];
        if (row[4] < 0 || row[4] > 8)
            return;
        int id = int(row[4]);
        Vec pole = vec(row + 11), east = vec(row + 14), prime = vec(row + 17);
        if (center.z <= nearZ + R || R <= 0)
            return;
        double u = w * .5 + f * center.x / center.z, v = h * .5 - f * center.y / center.z;
        double size = f * R / center.z;
        double bound = size * (id == 0 ? 4.6 : (id == 6 ? 2.42 : 1.05)) *
                           (1 + max(abs(center.x), abs(center.y)) / center.z) / (1 - R / center.z) +
                       2;
        int left = int(clamp(u - bound, 0., double(w))),
            right = int(clamp(u + bound, -1., double(w - 1)));
        int top = int(clamp(v - bound, 0., double(h))),
            bottom = int(clamp(v + bound, -1., double(h - 1)));
        double c2 = center.dot(center) - R * R;
        for (int y = top; y <= bottom; y++)
            for (int x = left; x <= right; x++) {
                int i = y * w + x;
                Vec ray{(x + .5 - w * .5) / f, (h * .5 - y - .5) / f, 1.};
                double a = ray.dot(ray), b = ray.dot(center), disc = b * b - a * c2;
                if (id == 0 && disc < 0 && depth[i] > center.z) {
                    double h2 = ((x - u) * (x - u) + (y - v) * (y - v)) / (size * size);
                    paint(i, color(i) + base * (.36 * exp(-.19 * h2) + .63 * exp(-1.5 * h2)));
                }
                if (disc >= 0) {
                    double z = (b - sqrt(disc)) / a;
                    if (z > nearZ && z < depth[i]) {
                        Vec n = (ray * z - center) * (1 / R);
                        double mu = sat(-n.dot(ray) / sqrt(a));
                        double lit = sat(n.dot(light)), lat = n.dot(pole);
                        double lon = atan2(n.dot(east), n.dot(prime));
                        double wave = sin(9 * lon + 7 * lat) + .45 * sin(22 * lon - 15 * lat) +
                                      .24 * sin(67 * lon + 33 * lat);
                        Vec albedo = base;
                        if (id == 3) {
                            int ix = int(clamp((lon / pi + 1) * 512, 0., 1023.));
                            int iy =
                                int(clamp((.5 - asin(clamp(lat, -1., 1.)) / pi) * 512, 0., 511.));
                            albedo = land[iy * 1024 + ix] ? Vec{98, 144, 95} : Vec{26, 90, 175};
                            double cloud = sat((sin(29 * lat + wave * 2) + wave - .95) * .57);
                            albedo = albedo * (1 - cloud) + Vec{229, 243, 254} * cloud;
                            if (abs(lat) > .97)
                                albedo = {210, 236, 249};
                        } else if (id == 5 || id == 6) {
                            double s = lat + .009 * wave * (1 - lat * lat);
                            double band = sin(36 * s) + .46 * sin(84 * s) + .22 * sin(191 * s);
                            double k = id == 5 ? .18 : .065;
                            albedo = base * (.96 + k * band);
                            albedo.z *= 1 + .11 * band;
                        } else if (id == 4 || id == 1) {
                            albedo = base * (.93 + .10 * wave + .06 * sin(15 * lat + lon * 3));
                            if (id == 4 && abs(lat) > .975)
                                albedo = {214, 201, 177};
                        } else if (id == 2 || id > 6)
                            albedo = base * (.97 + .05 * sin(26 * lat + .7 * wave));
                        if (id == 6 && abs(light.dot(pole)) > 1e-6) {
                            double t = -lat / light.dot(pole);
                            double radius = (n + light * t).norm();
                            if (t > 0 && radius > 1.21 && radius < 2.27)
                                lit *= .45;
                        }
                        double ambient = size < 22 ? .32 : .14;
                        Vec shade = albedo * (ambient + (1.10 - ambient) * sqrt(lit)) +
                                    Vec{26, 42, 68} * ((1 - mu) * (1 - mu) * (.3 + lit));
                        if (id == 0)
                            shade = Vec{255, 212, 117} * (.88 + .26 * sqrt(mu) + .035 * wave);
                        paint(i, shade);
                        depth[i] = z;
                    }
                }
                if (id == 6 && abs(ray.dot(pole)) > 1e-8) {
                    double z = center.dot(pole) / ray.dot(pole);
                    if (z < nearZ || z >= depth[i])
                        continue;
                    Vec radial = (ray * z - center) * (1 / R);
                    double r = radial.norm();
                    if (r < 1.22 || r > 2.27 || (r > 1.94 && r < 2.01))
                        continue;
                    double t = -radial.dot(light);
                    double sunlit = (t > 0 && radial.dot(radial) - t * t < 1.) ? .18 : 1.;
                    double k = (.84 + .08 * sin(114 * r) + .035 * sin(442 * r)) * sunlit;
                    double opacity = r < 1.5 ? .46 : (r > 2 ? .74 : .92);
                    paint(i, color(i) * (1 - opacity) + Vec{238, 216, 171} * (opacity * k));
                    depth[i] = z;
                }
            }
    }
};
} // namespace
static PyObject *render(PyObject *, PyObject *args) {
    Py_buffer clouds, paths, bodies, land;
    int w, h;
    double focal;
    if (!PyArg_ParseTuple(args, "iidy*y*y*y*", &w, &h, &focal, &clouds, &paths, &bodies, &land))
        return nullptr;
    PyObject *out = nullptr;
    if (w < 1 || h < 1 || w > 8192 || h > 8192 || !(focal > 0 && focal < 65536) ||
        clouds.len % 56 || paths.len % 72 || bodies.len % 160 || land.len != 1024 * 512) {
        PyErr_SetString(PyExc_ValueError, "Invalid scene buffers");
    } else if ((out = PyBytes_FromStringAndSize(nullptr, 4 * w * h))) {
        try {
            Scene scene(w, h, focal, (unsigned char *)PyBytes_AS_STRING(out),
                        (unsigned char *)land.buf);
            auto draw = [&](Py_buffer buf, int n, void (Scene::*drawOne)(const double *)) {
                double row[20];
                for (Py_ssize_t i = 0; i < buf.len; i += n * 8) {
                    memcpy(row, (const char *)buf.buf + i, n * 8);
                    bool valid = true;
                    for (int j = 0; j < n; j++)
                        if (!isfinite(row[j]) || abs(row[j]) > 1e15)
                            valid = false;
                    if (valid)
                        (scene.*drawOne)(row);
                }
            };
            Py_BEGIN_ALLOW_THREADS draw(clouds, 7, &Scene::splat);
            draw(paths, 9, &Scene::segment);
            draw(bodies, 20, &Scene::body);
            Py_END_ALLOW_THREADS
        } catch (const bad_alloc &) {
            Py_CLEAR(out);
            PyErr_NoMemory();
        }
    }
    PyBuffer_Release(&clouds);
    PyBuffer_Release(&paths);
    PyBuffer_Release(&bodies);
    PyBuffer_Release(&land);
    return out;
}
static PyMethodDef methods[] = {
    {"render", render, METH_VARARGS, "Render a camera-space scene in RGBA."}, {nullptr}};
static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "_scene", nullptr, -1, methods};
PyMODINIT_FUNC PyInit__scene(void) { return PyModule_Create(&module); }
