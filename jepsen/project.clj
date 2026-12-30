(defproject jepsen.bloodpact "0.1.0"
  :description "Official Jepsen & Knossos/Elle linearizability test suite for bloodpact (VSR+PAR + SWIM/Lifeguard)"
  :url "https://github.com/mcroydon/bloodpact"
  :license {:name "MIT"
            :url "https://opensource.org/licenses/MIT"}
  :dependencies [[org.clojure/clojure "1.11.1"]
                 [jepsen "0.3.8"]
                 [knossos "0.3.12"]
                 [elle "0.2.1"]
                 [clj-http "3.13.0"]
                 [cheshire "5.13.0"]]
  :main jepsen.bloodpact
  :jvm-opts ["-Djava.awt.headless=true" "-server"])
