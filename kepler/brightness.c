#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <string.h>
static PyObject *integrate(PyObject *self, PyObject *args) {
    Py_buffer s,e,n,a;
    double k;
    if(!PyArg_ParseTuple(args,"y*y*y*y*d",&s,&e,&n,&a,&k)) return NULL;
    PyObject *result = NULL;
    if(s.len!=e.len || s.len%24 || n.len%24 || n.len/3!=a.len) {
        PyErr_SetString(PyExc_ValueError,"Expected triples of doubles and one area per facet");
        goto done;
    }
    result=PyBytes_FromStringAndSize(NULL,s.len/3);
    if(!result) goto done;
    char *out=PyBytes_AS_STRING(result);
    Py_BEGIN_ALLOW_THREADS
    for(Py_ssize_t i=0;i<s.len;i+=24) {
        double u[3],v[3],sum=0;
        memcpy(u,(char*)s.buf+i,24);
        memcpy(v,(char*)e.buf+i,24);
        for(Py_ssize_t j=0;j<n.len;j+=24) {
            double r[3],area;
            memcpy(r,(char*)n.buf+j,24);
            double p=r[0]*u[0]+r[1]*u[1]+r[2]*u[2];
            double q=r[0]*v[0]+r[1]*v[1]+r[2]*v[2];
            if(p>0 && q>0) {
                memcpy(&area,(char*)a.buf+j/3,8);
                sum+=area*p*q*((1-k)/(p+q)+k);
            }
        }
        memcpy(out+i/3,&sum,8);
    }
    Py_END_ALLOW_THREADS
done:
    PyBuffer_Release(&s);PyBuffer_Release(&e);PyBuffer_Release(&n);PyBuffer_Release(&a);
    return result;
}
static PyMethodDef methods[]={{"integrate",integrate,METH_VARARGS,"LS/Lambert visible facet quadrature"},{NULL}};
static struct PyModuleDef mod={PyModuleDef_HEAD_INIT,"_facets",NULL,-1,methods};
PyMODINIT_FUNC PyInit__facets(void){return PyModule_Create(&mod);}
