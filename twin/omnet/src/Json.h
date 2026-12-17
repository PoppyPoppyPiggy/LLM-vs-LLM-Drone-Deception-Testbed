// Minimal JSON reader and writer for the hdsim gateway protocol (hdsim/twin/protocol.py).
// One object per line; values are null, bool, number, string, array or object. No external dependency.
#ifndef TWIN_JSON_H
#define TWIN_JSON_H

#include <cmath>
#include <cstdio>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

namespace twin {

struct JVal {
    enum Type { NUL, BOOL, NUM, STR, ARR, OBJ } type = NUL;
    bool b = false;
    double n = 0;
    std::string s;
    std::vector<JVal> a;
    std::map<std::string, JVal> o;

    bool has(const std::string& k) const { return type == OBJ && o.count(k) > 0; }
    const JVal& at(const std::string& k) const {
        auto it = o.find(k);
        if (type != OBJ || it == o.end())
            throw std::runtime_error("missing field '" + k + "'");
        return it->second;
    }
    const std::string& str() const { if (type != STR) throw std::runtime_error("not a string"); return s; }
    double num() const { if (type != NUM) throw std::runtime_error("not a number"); return n; }
};

class JParser {
    const std::string& t;
    size_t i = 0;

    void ws() { while (i < t.size() && (t[i] == ' ' || t[i] == '\t' || t[i] == '\r' || t[i] == '\n')) i++; }
    char peek() { ws(); if (i >= t.size()) throw std::runtime_error("unexpected end"); return t[i]; }
    void expect(char c) { if (peek() != c) throw std::runtime_error(std::string("expected '") + c + "'"); i++; }
    static void utf8(std::string& out, unsigned cp) {
        if (cp < 0x80) out += (char)cp;
        else if (cp < 0x800) { out += (char)(0xC0 | (cp >> 6)); out += (char)(0x80 | (cp & 0x3F)); }
        else { out += (char)(0xE0 | (cp >> 12)); out += (char)(0x80 | ((cp >> 6) & 0x3F)); out += (char)(0x80 | (cp & 0x3F)); }
    }
    std::string string() {
        expect('"');
        std::string out;
        while (true) {
            if (i >= t.size()) throw std::runtime_error("unterminated string");
            char c = t[i++];
            if (c == '"') return out;
            if (c != '\\') { out += c; continue; }
            if (i >= t.size()) throw std::runtime_error("bad escape");
            char e = t[i++];
            switch (e) {
                case '"': out += '"'; break;
                case '\\': out += '\\'; break;
                case '/': out += '/'; break;
                case 'b': out += '\b'; break;
                case 'f': out += '\f'; break;
                case 'n': out += '\n'; break;
                case 'r': out += '\r'; break;
                case 't': out += '\t'; break;
                case 'u': {
                    if (i + 4 > t.size()) throw std::runtime_error("bad \\u escape");
                    unsigned cp = std::stoul(t.substr(i, 4), nullptr, 16);
                    i += 4;
                    utf8(out, cp);
                    break;
                }
                default: throw std::runtime_error("bad escape");
            }
        }
    }
    JVal value() {
        JVal v;
        char c = peek();
        if (c == '{') {
            i++;
            v.type = JVal::OBJ;
            if (peek() == '}') { i++; return v; }
            while (true) {
                std::string k = string();
                expect(':');
                v.o[k] = value();
                char d = peek();
                i++;
                if (d == '}') return v;
                if (d != ',') throw std::runtime_error("expected ',' or '}'");
            }
        }
        if (c == '[') {
            i++;
            v.type = JVal::ARR;
            if (peek() == ']') { i++; return v; }
            while (true) {
                v.a.push_back(value());
                char d = peek();
                i++;
                if (d == ']') return v;
                if (d != ',') throw std::runtime_error("expected ',' or ']'");
            }
        }
        if (c == '"') { v.type = JVal::STR; v.s = string(); return v; }
        if (t.compare(i, 4, "true") == 0) { i += 4; v.type = JVal::BOOL; v.b = true; return v; }
        if (t.compare(i, 5, "false") == 0) { i += 5; v.type = JVal::BOOL; v.b = false; return v; }
        if (t.compare(i, 4, "null") == 0) { i += 4; return v; }
        size_t used = 0;
        v.type = JVal::NUM;
        v.n = std::stod(t.substr(i), &used);
        if (used == 0) throw std::runtime_error("bad value");
        i += used;
        return v;
    }

  public:
    explicit JParser(const std::string& text) : t(text) {}
    JVal parse() {
        JVal v = value();
        ws();
        if (i != t.size()) throw std::runtime_error("trailing characters");
        return v;
    }
};

inline std::string jstr(const std::string& s)
{
    std::string out = "\"";
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) { char b[8]; snprintf(b, sizeof(b), "\\u%04x", c); out += b; }
                else out += (char)c;
        }
    }
    return out + "\"";
}

inline std::string jnum(double x)
{
    if (!std::isfinite(x))
        return "null";
    char b[40];
    snprintf(b, sizeof(b), "%.9g", x);
    return b;
}

}  // namespace twin

#endif
