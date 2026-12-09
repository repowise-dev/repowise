#pragma once

template <typename T>
inline T checked_ratio(T total, T parts) {
    T per = total / parts;
    return per;
}
