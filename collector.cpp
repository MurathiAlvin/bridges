#include <algorithm>
#include <chrono>
#include <cctype>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>
#include <unistd.h>

namespace fs = std::filesystem;

struct CpuSnapshot {
    uint64_t  user = 0;
    uint64_t nice = 0;
    uint64_t system= 0;
    uint64_t idle = 0;
    uint64_t iowait = 0;
    uint64_t irq = 0;
    uint64_t softirq = 0;
    uint64_t steal = 0;
    bool valid = false;

};

struct TelemetryData {
    uint64_t timestamp_epoch_sec = 0;
    std::string status = "ok";

    unsigned int cpu_cores = 1;
    double cpu_usage_percent = 0.0;
    uint64_t process_count = 0;

    uint64_t ram_total_bytes = 0;
    uint64_t ram_available_bytes = 0;
    uint64_t ram_used_bytes = 0;

    std::string storage_mount = "/";
    uint64_t storage_total_bytes = 0;
    uint64_t storage_used_bytes = 0;
    uint64_t storage_available_bytes = 0;
};

struct Config {
    std::string target_mount = "/";
    std::string output_path  = "telemetry.json";
    int sample_delay_ms  = 200;
};

uint64_t current_unix_epoch_seconds() {
    const auto now = std::chrono::system_clock::now();
    return std::chrono::duration_cast<std::chrono::seconds>(now.time_since_epoch()).count();
}

unsigned int get_available_cores() {
    const unsigned int cores = std::thread::hardware_concurrency();
    return (cores == 0) ? 1u : cores;
}

CpuSnapshot read_cpu_snapshot() {
    CpuSnapshot snap;
    std::ifstream file("/proc/stat");
    if (!file.is_open()) {
        return snap;
    }
    std::string line;
    while (std::getline(file ,line)) {
        if (line.rfind("cpu", 0) == 0) {
            std::istringstream iss(line);
            std::string label;
            if (iss >> label
                >> snap.user
                >> snap.nice
                >> snap.system
                >> snap.idle
                >> snap.iowait
                >> snap.irq
                >> snap.softirq
                >> snap.steal) {
                snap.valid = true;
            }
            break;
        }
    }
    return snap;
}
double calculate_cpu_usage(const CpuSnapshot& s1, const CpuSnapshot& s2) {
    if (!s1.valid || !s2.valid) {
        return 0.0;
    }

    const uint64_t idle1 = s1.idle + s1.iowait;
    const uint64_t idle2 = s2.idle + s2.iowait;

    const uint64_t non_idle1 = s1.user + s1.nice + s1.system + s1.irq + s1.softirq + s1.steal;
    const uint64_t non_idle2 = s2.user + s2.nice + s2.system + s2.irq + s2.softirq + s2.steal;

    const uint64_t total1 = idle1 + non_idle1;
    const uint64_t total2 = idle2 + non_idle2;

    if (total2 <= total1) {
        return 0.0;
    }

    const double total_delta = static_cast<double>(total2 - total1);
    const double idle_delta = (idle2 >= idle1) ? static_cast<double>(idle2 - idle1) : 0.0;
    const double active_delta = (total_delta > idle_delta) ? (total_delta - idle_delta) : 0.0;

    double usage = (active_delta / total_delta) * 100.0;
    if (usage < 0.0) {
        usage = 0.0;
    } else if (usage > 100.0) {
        usage = 100.0;
    }
    return usage;
}

bool is_all_digits(const std::string& s) {
    if (s.empty()) {
        return false;
    }
    return std::all_of(s.begin(), s.end(), [](unsigned char ch) {
        return std::isdigit(ch) != 0;
    });
}
uint64_t count_processes() {
    uint64_t count = 0;
    std::error_code ec;
    const fs::path proc_path("/proc");

    if (!fs::exists(proc_path, ec) || ec) {
        return 0;
    }

    fs::directory_iterator it(proc_path, fs::directory_options::skip_permission_denied, ec);
    fs::directory_iterator end;

    for (; it != end; it.increment(ec)) {
        if (ec) {
            ec.clear();
            continue;
        }
        std::error_code type_ec;
        if (it->is_directory(type_ec) && !type_ec) {
            const std::string name = it->path().filename().string();
            if (is_all_digits(name)) {
                ++count;
            }
        }
    }
    return count;
}

bool collect_memory_metrics(TelemetryData& out_data) {
    std::ifstream file("/proc/meminfo");
    if (!file.is_open()) {
        return false;
    }

    uint64_t mem_total_kb = 0;
    uint64_t mem_available_kb = 0;
    uint64_t mem_free_kb = 0;
    uint64_t buffers_kb = 0;
    uint64_t cached_kb = 0;

    std::string line;
    while (std::getline(file, line)) {
        std::istringstream iss(line);
        std::string key;
        uint64_t value_kb = 0;
        if (!(iss >> key >> value_kb)) {
            continue;
        }

        if (key == "MemTotal:") {
            mem_total_kb = value_kb;
        } else if (key == "MemAvailable:") {
            mem_available_kb = value_kb;
        } else if (key == "MemFree:") {
            mem_free_kb = value_kb;
        } else if (key == "Buffers:") {
            buffers_kb = value_kb;
        } else if (key == "Cached:") {
            cached_kb = value_kb;
        }
    }
    if  (mem_total_kb == 0) {
        return false;
    }

    out_data.ram_total_bytes = mem_total_kb * 1024ULL;

    if (mem_available_kb > 0) {
        out_data.ram_available_bytes = mem_available_kb * 1024ULL;
    } else {
        const uint64_t reclaimable_kb = buffers_kb + cached_kb;
        out_data.ram_available_bytes = (mem_free_kb + reclaimable_kb) * 1024ULL;
    }

    if (out_data.ram_available_bytes > out_data.ram_total_bytes) {
        out_data.ram_available_bytes = out_data.ram_total_bytes;
    }

    out_data.ram_used_bytes = out_data.ram_total_bytes - out_data.ram_available_bytes;
    return true;

}

bool collect_storage_metrics(const std::string& mount_path, TelemetryData& out_data) {
    std::error_code ec;
    const fs::space_info info = fs::space(mount_path, ec);
    if (ec) {
        return false;
    }

    out_data.storage_mount = mount_path;
    out_data.storage_total_bytes = static_cast<u_int64_t>(info.capacity);
    out_data.storage_available_bytes = static_cast<uint64_t>(info.available);
    out_data.storage_used_bytes =
        (info.capacity >= info.free) ? static_cast<uint64_t>(info.capacity - info.free) : 0ULL;
    return true;
    
}

std::string escape_json_string(const std::string& input) {
    std::ostringstream oss;
    for (unsigned char ch : input) {
        switch (ch) {
            case '"':  oss << "\\\""; break;
            case '\\': oss << "\\\\"; break;
            case '\b': oss << "\\b";  break;
            case '\f': oss << "\\f";  break;
            case '\n': oss << "\\n";  break;
            case '\r': oss << "\\r";  break;
            case '\t': oss << "\\t";  break;
            default:
                if (ch < 0x20) {
                    oss << "\\u00"
                        << std::hex << std::nouppercase << std::setw(2) << std::setfill('0')
                        << static_cast<int>(ch)
                        << std::dec;
                } else {
                    oss << static_cast<char>(ch);
                }
                break;
        }
    }
    return oss.str();
}

std::string build_json_payload(const TelemetryData& data) {
    std::ostringstream oss;
    oss << "{\n"
        << "  \"timestamp\": " << data.timestamp_epoch_sec << ",\n"
        << "  \"status\": \"" << escape_json_string(data.status) << "\",\n"
        << "  \"cpu\": {\n"
        << "    \"cores\": " << data.cpu_cores << ",\n"
        << "    \"usage_percent\": " << std::fixed << std::setprecision(2) << data.cpu_usage_percent << ",\n"
        << "    \"processes\": " << data.process_count << "\n"
        << "  },\n"
        << "  \"memory\": {\n"
        << "    \"total_bytes\": " << data.ram_total_bytes << ",\n"
        << "    \"available_bytes\": " << data.ram_available_bytes << ",\n"
        << "    \"used_bytes\": " << data.ram_used_bytes << "\n"
        << "  },\n"
        << "  \"storage\": {\n"
        << "    \"mount\": \"" << escape_json_string(data.storage_mount) << "\",\n"
        << "    \"total_bytes\": " << data.storage_total_bytes << ",\n"
        << "    \"used_bytes\": " << data.storage_used_bytes << ",\n"
        << "    \"available_bytes\": " << data.storage_available_bytes << "\n"
        << "  }\n"
        << "}\n";
    return oss.str();
}

bool write_file_atomically(const std::string& target_path, const std::string& content) {
    const fs::path target(target_path);
    const std::string pid_suffix = std::to_string(static_cast<long>(::getpid()));
    const fs::path temp_path = target.string() + ".temp." + pid_suffix;

    {
        std::ofstream out(temp_path, std::ios::out | std::ios::trunc);
        if (!out.is_open()) {
            return false;
        }
        out << content;
        out.flush();
        if (!out.good()) {
            out.close();
            std::error_code rm_ec;
            fs::remove(temp_path, rm_ec);
            return false;
        }
    }

    std::error_code rename_ec;
    fs::rename(temp_path, target, rename_ec);
    if (rename_ec) {
        std::error_code rm_ec;
        fs::remove(temp_path, rm_ec);
        return false;
    }
    return true;
}

void parse_cli_args(int argc, char* argv[], Config& cfg) {
    for (int i =1; i < argc; ++i) {
        const std::string arg = argv[i];
        if (arg == "--output" && i + 1 < argc) {
            cfg.output_path = argv[++i];
        } else if (arg == "--mount" && i + 1 < argc) {
            cfg.target_mount = argv[++i];
        } else if  (arg == "--delay-ms" && i + 1 < argc) {
            try {
                const int val = std::stoi(argv[++i]);
                if (val >=50 && val <= 10000) {
                    cfg.sample_delay_ms = val;
                }
                
            }  catch (...) {
                // keep default delay on invalid input
            }
        }
    }
}

int main(int argc, char* argv[]) {
    Config cfg;
    parse_cli_args(argc, argv, cfg);

    TelemetryData data;
    data.timestamp_epoch_sec = current_unix_epoch_seconds();

    bool all_ok = true;

    data.cpu_cores = get_available_cores();
    const CpuSnapshot snap1 = read_cpu_snapshot();
    std::this_thread::sleep_for(std::chrono::microseconds(cfg.sample_delay_ms));
    const CpuSnapshot snap2 = read_cpu_snapshot();
    if (!snap1.valid || !snap2.valid) {
        all_ok = false;
    }
    data.cpu_usage_percent = calculate_cpu_usage(snap1, snap2);
    data.process_count =  count_processes();

    if (!collect_memory_metrics(data)) {
        all_ok = false;
    }

    if (!collect_storage_metrics(cfg.target_mount, data)) {
        all_ok = false;
    }

    data.status = all_ok ? "ok" : "partial";

    const std::string json_payload = build_json_payload(data);
    if (!write_file_atomically(cfg.output_path, json_payload)) {
        std::cerr << "Failed to write telemetry JSON to: " << cfg.output_path << "\n";
        return 1;
    }
    return 0;
}

